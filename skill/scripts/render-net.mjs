// The network side of render.mjs: which host:port may be reached, which addresses are public, and the proxy that enforces both.

import dns from 'node:dns';
import { createServer, request as httpRequest } from 'node:http';
import { BlockList, connect, isIP } from 'node:net';
import { networkInterfaces } from 'node:os';
import { pipeline } from 'node:stream';

export const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

// IANA special-purpose registries; IPv6 outside 2000::/3 is refused as a whole, which covers ::1, fc00::/7, fe80::/10,
// fec0::/10, ff00::/8 and the NAT64 range 64:ff9b::/96.
const SPECIAL_V4 = ['0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16', '172.16.0.0/12', '192.0.0.0/24',
  '192.0.2.0/24', '192.88.99.0/24', '192.168.0.0/16', '198.18.0.0/15', '198.51.100.0/24', '203.0.113.0/24', '224.0.0.0/4', '240.0.0.0/4'];
const SPECIAL_V6 = ['2001::/23', '2001:db8::/32', '2002::/16', '3fff::/20'];

function blockList(family, ranges) {
  const list = new BlockList();
  for (const range of ranges) { const [net, prefix] = range.split('/'); list.addSubnet(net, Number(prefix), family); }
  return list;
}
const specialV4 = blockList('ipv4', SPECIAL_V4);
const specialV6 = blockList('ipv6', SPECIAL_V6);
const unicastV6 = blockList('ipv6', ['2000::/3']);
const mappedV6 = blockList('ipv6', ['::ffff:0:0/96']);

export function isPublicAddress(address) {
  const family = isIP(address);
  if (family === 4) return !specialV4.check(address, 'ipv4');
  if (family !== 6 || address.includes('%')) return false;
  if (mappedV6.check(address, 'ipv6')) return !specialV4.check(address, 'ipv6'); // BlockList compares the IPv4 inside
  return unicastV6.check(address, 'ipv6') && !specialV6.check(address, 'ipv6');
}

const bare = (hostname) => hostname.replace(/^\[|\]$/g, '');

/** A public address of this computer itself leads to its local servers. */
const isOwn = (address) => {
  const own = new BlockList(); // compares numbers, so ::ffff:a.b.c.d is found under a.b.c.d too
  for (const i of Object.values(networkInterfaces()).flat()) own.addAddress(i.address.split('%')[0], isIP(i.address.split('%')[0]) === 6 ? 'ipv6' : 'ipv4');
  return own.check(address, isIP(address) === 6 ? 'ipv6' : 'ipv4');
};

/** host -> its checked addresses. One DNS lookup per host for the whole run, so a later answer cannot replace the checked one. */
export function makeResolver(allowPrivate) {
  const known = new Map();
  const lookup = (host) => new Promise((ok, no) => {
    dns.lookup(host, { all: true }, (error, found) => {
      if (error || !found.length) { known.delete(host); no(new Error(`cannot resolve ${host}: ${error?.code || 'no address'}`)); return; }
      const bad = allowPrivate ? null : found.find((a) => !isPublicAddress(a.address) || isOwn(a.address));
      if (bad) no(new Error(`refused: ${host} has the non-public address ${bad.address} (--allow-private permits it)`));
      else ok(found);
    });
  });
  return (hostname) => {
    const host = bare(hostname).toLowerCase();
    if (!known.has(host)) known.set(host, lookup(host));
    return known.get(host);
  };
}

/** net.connect option: answers with the checked addresses instead of asking DNS again. */
const pinned = (addresses) => (_host, options, done) => {
  if (options.all) done(null, addresses);
  else done(null, addresses[0].address, addresses[0].family);
};

const DEFAULT_PORT = { 'http:': '80', 'ws:': '80', 'https:': '443', 'wss:': '443' };
const hostPort = (u) => `${u.hostname.toLowerCase()}:${u.port || DEFAULT_PORT[u.protocol]}`;

/** Set of host:port. An input URL on a default port opens 80 and 443 of its host, a bare extra host too. */
export function buildAllowList(urls, extraHosts) {
  const allow = new Set();
  const both = (host) => { allow.add(`${host}:80`); allow.add(`${host}:443`); };
  for (const url of urls) {
    const u = new URL(url);
    if (u.port) allow.add(hostPort(u)); else both(u.hostname.toLowerCase());
  }
  for (const entry of extraHosts) {
    const m = /^(\[[^\]]+\]|[^:/?#@\s]+)(?::(\d{1,5}))?$/.exec(entry);
    if (!m || !URL.canParse(`http://${entry}`)) throw new Error(`bad host in --allow-hosts: ${entry}`);
    const host = new URL(`http://${m[1]}`).hostname.toLowerCase();
    if (m[2]) allow.add(`${host}:${Number(m[2])}`); else both(host);
  }
  return allow;
}

export const hostAllowed = (allow, url) => URL.canParse(url) && allow.has(hostPort(new URL(url)));

/** Every byte Chromium sends goes through here. Off the list or not a read: 403. Not a public address: the connection is dropped. */
export async function startProxy(allow, resolveHost) {
  const sockets = new Set();
  const server = createServer(async (req, res) => {
    if (!hostAllowed(allow, req.url) || !req.url.startsWith('http:') || !SAFE_METHODS.has(req.method)) { res.writeHead(403).end(); return; }
    const u = new URL(req.url);
    const headers = { ...req.headers };
    delete headers['proxy-connection'];
    let addresses;
    try { addresses = await resolveHost(u.hostname); } catch { res.destroy(); return; }
    if (res.destroyed) return;
    const target = { hostname: bare(u.hostname), port: u.port || 80, path: u.pathname + u.search, method: req.method, headers, lookup: pinned(addresses) };
    const up = httpRequest(target, (r) => {
      try { res.writeHead(r.statusCode, r.headers); } catch { r.destroy(); res.writeHead(502).end(); return; } // a status or header Node refuses
      pipeline(r, res, () => {}); // a cut answer is passed on as cut, not as complete
    });
    up.on('error', () => res.destroy());
    res.on('close', () => up.destroy());
    req.pipe(up);
  });
  server.on('connect', async (req, client, head) => {
    client.on('error', () => {});
    const url = `https://${req.url}`;
    if (!hostAllowed(allow, url)) { client.end('HTTP/1.1 403 Forbidden\r\n\r\n'); return; }
    const u = new URL(url);
    let addresses;
    try { addresses = await resolveHost(u.hostname); } catch { client.destroy(); return; }
    if (client.destroyed) return;
    const up = connect({ port: Number(u.port || 443), host: bare(u.hostname), lookup: pinned(addresses) }, () => {
      client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      up.write(head);
      up.pipe(client);
      client.pipe(up);
    });
    up.on('error', () => client.destroy());
    client.on('close', () => up.destroy());
  });
  server.on('connection', (s) => { sockets.add(s); s.on('close', () => sockets.delete(s)); });
  await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
  return { url: `http://127.0.0.1:${server.address().port}`, close: () => { sockets.forEach((s) => s.destroy()); server.close(); } };
}
