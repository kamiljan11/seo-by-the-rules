"""Tests for render.mjs: local fixture pages, real Chromium. Run: ciezkie python3 -m unittest test_render (from scripts/)."""
import contextlib
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

SCRIPT = Path(__file__).with_name("render.mjs")
NET = Path(__file__).with_name("render-net.mjs")
RUNTIME = Path(__file__).resolve().parent.parent / "package.json"


def missing_runtime():
    if not RUNTIME.exists():
        return f"Playwright runtime missing ({RUNTIME})"
    probe = ("const{createRequire}=require('module');createRequire(process.argv[1])('playwright').chromium.launch()"
             ".then(b=>b.close()).catch(e=>{console.error(e.message);process.exit(1)})")
    try:
        r = subprocess.run(["node", "-e", probe, str(RUNTIME)], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Playwright runtime unusable: {e}"
    return None if r.returncode == 0 else f"Playwright runtime unusable: {r.stderr.strip()[:300]}"


def page(body, head=""):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>Fixture</title>{head}</head><body>{body}</body></html>")


SPAM = "cheap flights cheap hotels cheap flights cheap hotels best cheap flights Reykjavik cheap hotels deals today"
PAGES = {
    "/js": page('<div id="app"></div><script>setTimeout(()=>{app.innerHTML="<h1>Rendered by script</h1><p>Only after JS</p>'
                '<a href=\\"/x\\" rel=\\"nofollow\\">More</a>"},100)</script>'),
    "/hidden": page(f"""<style>.sr-only{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}}
        .skip{{position:absolute;left:-9999px}} .panel{{display:none}}</style>
      <a class="skip" href="#main">Skip to content</a><span class="sr-only">Opens in a new window</span>
      <main id="main"><h1>Shop</h1><p style="color:#fff">{SPAM}</p>
      <button aria-controls="a1" aria-expanded="false">Delivery</button><div id="a1" class="panel">We deliver on weekdays.</div>
      <details><summary>Returns</summary><p>Thirty days.</p></details>
      <div style="font-size:0">tiny invisible keywords</div>
      <div style="overflow-x:clip"><div style="display:flex;overflow-x:auto"><p style="min-width:600px">First card</p><p style="min-width:600px">Swipe to reach me</p></div></div>
      <div style="position:relative;height:200px"><img alt="" width="300" height="200" style="position:absolute;top:0;left:0">
      <p style="position:relative;color:#fff">Headline over photo</p></div>
      <div style="background:linear-gradient(#000,#333)"><p style="color:#fff">On a gradient</p></div>
      <div style="position:relative"><p style="margin:0">Buried sentence here</p>
      <div style="position:absolute;inset:0;background:#eee"></div></div></main>"""),
    "/overlay": page('<main><h1>Article</h1><p>Real content of the page.</p></main><div id="promo" style="position:fixed;inset:0;'
                     'background:#123;color:#fff;z-index:99"><p>50% off today, subscribe to our newsletter</p></div>'),
    "/history": page('<h1>H</h1><script>history.pushState({},"","?a=1");addEventListener("popstate",()=>{})</script>'),
    "/mutate": page('<h1>H</h1><script>document.title="Changed by JS";const l=document.createElement("link");l.rel="canonical";'
                    'l.href="/other";document.head.append(l)</script>', '<link rel="canonical" href="/mutate">'),
    "/redirect": page("<p>moving</p>", '<meta http-equiv="refresh" content="0;url=/js">'),
    "/wide": page('<div class="bar" style="position:absolute;top:0;left:0;width:380px;height:9px"></div><header><nav class="menu">Menu</nav></header>'
                  '<main class="text"><h1 class="long">Weizensauerteigbrotbackanleitungsseitenverzeichnisanfang</h1><p>Short.</p></main>',
                  "<style>body{margin:0} h1{font-size:40px}</style>"),
    "/table": page("<h1>H</h1><table class='prices'><tr>" + "<td style='min-width:90px'>Price</td>" * 6 + "</tr></table>"),
    "/images": page('<h1>H</h1><div style="height:3000px"></div><img class="late" data-src="/late.jpg" alt="Late loaf" width="200" height="100">'
                    '<img class="seen" data-src="/seen.jpg" alt="Seen loaf" width="200" height="100"><img class="plain" src="/plain.jpg" alt="Plain" loading="lazy">'
                    "<script>const [a,b]=document.images;addEventListener('scroll',()=>{a.src=a.dataset.src});"
                    "new IntersectionObserver((l)=>l.forEach((x)=>{if(x.isIntersecting)b.src=b.dataset.src})).observe(b)</script>"),
    "/phone": page('<style>@media(max-width:640px){.terms,.dup,.tab{display:none}.small{display:block}}@media(min-width:641px){.small{display:none}}</style>'
                   '<nav class="terms">Desktop menu words here</nav><h1>H</h1><table class="terms"><tr><td>Start 12 February</td><td>1490 PLN for the term</td></tr></table>'
                   '<p class="dup">Same words twice</p><p class="small">Same words twice</p>'
                   '<button aria-controls="t1" aria-expanded="false">More</button><div class="tab" id="t1">Opened by a button</div>'),
    "/data": page("<main><h1>Shop</h1><ul id='list'></ul><p id='own'></p></main><script>fetch('/list.json').then((r)=>r.json()).then((d)=>{"
                  "list.innerHTML=d.items.map((i)=>'<li>'+i.name+' for 4 EUR</li>').join('')});"
                  "fetch('/count').then(()=>{own.textContent='Words the page wrote by itself'})</script>"),
    "/list.json": json.dumps({"items": [{"name": "Żytni chleb na zakwasie"}, {"name": "Plum cake"}]}),
    "/write": page("<h1>H</h1><script>fetch('/w-fetch',{method:'POST',body:'x'}).catch(()=>{});fetch('/w-keep',{method:'PUT',keepalive:true,body:'x'}).catch(()=>{});"
                   "navigator.sendBeacon('/w-beacon','x');const x=new XMLHttpRequest();x.open('DELETE','/w-xhr');x.send();"
                   "new Worker('/post.js?w-worker');if(window.SharedWorker)new SharedWorker('/post.js?w-shared');document.title=typeof SharedWorker</script>"),
    "/post.js": "fetch('/' + location.search.slice(1), {method: 'POST', body: 'x'})",
    "/big": page("<h1>H</h1><script>const t=document.createElement('template');t.innerHTML='A'.repeat(20e6);document.body.append(t)</script>"),
    "/many": page("<h1>H</h1><script>for(let i=0;i<3100;i++){const a=document.createElement('a');a.href='/p'+i;a.textContent='page '+i;document.body.append(a,' ')}"
                  "const a=document.createElement('a');a.href='/'+'q'.repeat(9000);document.body.prepend(a);document.title='T'.repeat(5000);"
                  "for(let i=0;i<150;i++)fetch('/list.json?'+i)</script>"),
    "/heavy": page("<h1>H</h1><script>for(let i=0;i<2900;i++){const a=document.createElement('a');a.href='/'+'q'.repeat(1900);document.body.append(a)}</script>"),
    "/pics": page("<h1>H</h1>" + "".join(f"<img alt='' src='/pic{i}.png'>" for i in range(8))),
    "/broken-line": page("<link rel='stylesheet' href='/first-time-lost.css'><p>x</p>"),
    "/then-limited": page("<link rel='stylesheet' href='/lost.css'><p>x</p>"),
    "/then-bare": page("<link rel='stylesheet' href='/once.css'><script src='/first-time-lost.js'></script><p>x</p>"),
    "/then-whole": page("<link rel='stylesheet' href='/whole.css'><script>for(const a of ['http://ads.test/x.js?cb=','/gone.js?v=']){const s=document.createElement('script');s.src=a+Math.random();document.head.append(s)}</script><p>x</p>"),
    "/always-lost": page("<link rel='stylesheet' href='/lost.css'><p>x</p>"),
    "/busy": page("<p>x</p><script>addEventListener('load',()=>setTimeout(()=>{for(;;){}},50))</script>"),
}


class Handler(BaseHTTPRequestHandler):
    third_hits: ClassVar[list] = []
    posts: ClassVar[list] = []
    third_port: ClassVar[int] = 0
    hosts: ClassVar[list] = []
    opened: ClassVar[list] = []

    def do_GET(self):
        if self.path in ("/broken-line", "/always-lost", "/then-limited", "/then-bare", "/then-whole"):
            self.opened.append(self.path)
        if (self.path == "/then-limited" and self.opened.count(self.path) > 1) or (self.path == "/once.css" and self.opened.count("/then-bare") > 1):
            self.send_error(429)
            return
        if self.path == "/lost.css" or (self.path == "/first-time-lost.css" and self.opened.count("/broken-line") == 1) or (self.path == "/first-time-lost.js" and self.opened.count("/then-bare") == 1) or (self.path == "/whole.css" and self.opened.count("/then-whole") == 1):
            return  # the line breaks: no answer at all
        if self.connection.getsockname()[1] == self.third_port:
            self.third_hits.append(self.path)
        if self.path.startswith("/pic"):
            self.hosts.append(self.headers["Host"])
        if self.path == "/hang":
            time.sleep(8)
            return
        third = f"http://localhost:{self.third_port}"
        if self.path == "/bounce":
            self.send_response(302)
            self.send_header("Location", f"{third}/redirected")
            self.end_headers()
            return
        body = PAGES.get(self.path.split("?")[0])
        if self.path == "/third":
            body = page(f'<h1>T</h1><script src="{third}/t.js"></script><img alt="" src="/bounce">'
                        '<form method="post" action="/send"><input name="q"></form><script>document.forms[0].submit()</script>')
        if self.path == "/ports":
            other = f"127.0.0.1:{self.third_port}"
            body = page(f"<h1>P</h1><script>fetch('http://{other}/port-fetch',{{mode:'no-cors'}}).catch(()=>{{}});new WebSocket('ws://{other}/port-socket')</script>"
                        f"<iframe src='http://{other}/port-frame'></iframe>")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", ("text/javascript" if ".js" in self.path and ".json" not in self.path else "text/html") + "; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "nope").encode())

    def do_POST(self):
        self.posts.append(self.path)
        self.send_response(204)
        self.end_headers()

    do_PUT = do_DELETE = do_POST

    def log_message(self, format, *args):
        pass


class Server(ThreadingHTTPServer):
    request_queue_size = 256  # /many asks for 150 files at once; the usual queue of 5 refuses some of them on a busy computer


def serve():
    server = Server(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def stop(server):
    server.shutdown()
    server.server_close()


def run(*args, **env):
    return subprocess.run(["node", str(SCRIPT), *args], capture_output=True, text=True, timeout=240, check=False, env={**os.environ, **env})


def render(folder, urls, *args, **env):
    """Run render.mjs on {key: url}. -> (process result, {key: facts})."""
    listing = Path(folder) / "urls.json"
    listing.write_text(json.dumps([{"key": k, "url": u} for k, u in urls.items()]))
    result = run("--in", str(listing), "--out", str(folder), "--timeout", "4000", *args, **env)
    facts = {k: json.loads(f.read_text()) for k in urls if (f := Path(folder) / f"{k}.json").is_file()}
    return result, facts


def need_browser():
    reason = missing_runtime()
    if reason:
        raise unittest.SkipTest(reason)


def node(code):
    r = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60, check=False)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


class HostileAnswerTest(unittest.TestCase):
    def test_a_run_that_goes_on_counts_what_is_written_already(self):
        if reason := missing_runtime():
            self.skipTest(reason)
        with serve() as server, tempfile.TemporaryDirectory() as tmp:
            with (Path(tmp) / "earlier.html").open("wb") as f:
                f.truncate(200_000_001)
            result, facts = render(tmp, {"js": f"http://127.0.0.1:{server.server_address[1]}/js"}, "--allow-private")
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("site too large", facts["js"]["error"])

    def test_matching_lines_to_data_stops_in_time_and_says_so(self):
        found = node(f"""import {{ linesFrom }} from '{SCRIPT.with_name("render-match.mjs").as_uri()}';
            const words = (n, c) => Array.from({{ length: n }}, (_, i) => c + i.toString(36).padStart(5, '0'));
            const t = performance.now();
            const big = linesFrom(JSON.stringify(words(33000, 'a')), words(28000, 'b').join('\\n'), {{ left: 300 }});
            const tags = linesFrom(JSON.stringify(['<'.repeat(290000)]), 'one line', {{ left: 300 }});
            const ok = linesFrom(JSON.stringify({{ a: 'Plum cake' }}), 'Plum cake for 4 EUR\\nOur own words');
            console.log(JSON.stringify({{ cut: big.cut, left: big.left, tags: tags.cut, ms: performance.now() - t, ok: [ok.lines, ok.cut] }}));""")
        self.assertEqual((found["cut"], found["left"], found["tags"], found["ok"]), (True, 0, False, [["Plum cake for 4 EUR"], False]))
        self.assertLess(found["ms"], 3000)

    def test_proxy_survives_a_status_node_refuses(self):
        proxy = SCRIPT.with_name("render-net.mjs").as_uri()
        found = node(f"""import {{ startProxy }} from '{proxy}'; import net from 'node:net'; import http from 'node:http';
            const bad = net.createServer((s) => {{ s.on('error', () => {{}}); s.once('data', () => s.end('HTTP/1.1 099 Odd\\r\\nContent-Length: 0\\r\\n\\r\\n')); }});
            await new Promise((d) => bad.listen(0, '127.0.0.1', d));
            const host = '127.0.0.1:' + bad.address().port;
            const proxy = await startProxy(new Set([host]), async () => [{{ address: '127.0.0.1', family: 4 }}]);
            const at = new URL(proxy.url || proxy.server || 'http://127.0.0.1:' + proxy.port);
            const ask = () => new Promise((d) => http.get({{ host: at.hostname, port: at.port, path: `http://${{host}}/a.png` }}, (r) => {{ r.resume(); d(r.statusCode); }}).on('error', (e) => d(e.code)));
            console.log(JSON.stringify([await ask(), await ask()])); process.exit(0);""")
        self.assertEqual(found, [502, 502])


class ArgumentTest(unittest.TestCase):
    def test_bad_arguments_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            urls = Path(tmp) / "u.json"
            self.assertEqual(run().returncode, 2)
            for bad in ([{"key": "../x", "url": "http://127.0.0.1/"}], [{"key": "a", "url": "file:///etc/passwd"}], []):
                urls.write_text(json.dumps(bad))
                self.assertEqual(run("--in", str(urls), "--out", tmp).returncode, 2, bad)
            urls.write_text(json.dumps([{"key": "a", "url": "http://127.0.0.1/"}]))
            self.assertEqual(run("--in", str(urls), "--out", tmp, "--allow-hosts", "http://x.test/").returncode, 2)

    def test_browser_without_sandbox_is_not_started(self):
        stub = ("const fs=require('fs');exports.chromium={launch:async(o)=>{fs.appendFileSync(process.env.LAUNCH_LOG,JSON.stringify(o)+'\\n');"
                "throw new Error('launch: closed\\n  - [err] FATAL: No usable sandbox! Kernel says no.')}}")
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "node_modules/playwright"
            module.mkdir(parents=True)
            (module / "index.js").write_text(stub)
            (Path(tmp) / "package.json").write_text("{}")
            log = Path(tmp) / "log"
            (Path(tmp) / "a.json").write_text('{"title": "result of an older run"}')
            result, facts = render(tmp, {"a": "http://127.0.0.1:9/"}, SEO_PLAYWRIGHT_RUNTIME=str(Path(tmp) / "package.json"), LAUNCH_LOG=str(log))
            launches = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual((result.returncode, facts), (2, {}))
            self.assertIn("No usable sandbox! Kernel says no", result.stderr)
            # one more try with Chrome's root-owned helper where it is installed, never one without a sandbox
            self.assertIn([o.get("chromiumSandbox") for o in launches], ([True], [True, True]))
            self.assertFalse([o for o in launches if "--no-sandbox" in o.get("args", [])])


class AddressTest(unittest.TestCase):
    PUBLIC = ("8.8.8.8", "2606:4700::1111", "::ffff:8.8.8.8")
    REFUSED = ("127.0.0.1", "0.0.0.0", "10.1.2.3", "172.31.0.1", "192.168.1.1", "100.64.0.1", "169.254.169.254", "224.0.0.1", "240.0.0.1",
               "255.255.255.255", "::", "::1", "fc00::1", "fe80::1", "fe80::1%lo", "fec0::1", "ff02::1", "64:ff9b::7f00:1", "64:ff9b::808:808",
               "::ffff:127.0.0.1", "::ffff:a00:1", "::ffff:100.64.0.1", "2001:db8::1", "2002:7f00:1::", "not an address")

    def test_public_addresses(self):
        code = f"import {{isPublicAddress as p}} from {json.dumps(NET.as_uri())};console.log(JSON.stringify({json.dumps(self.PUBLIC + self.REFUSED)}.filter(p)))"
        self.assertEqual(node(code), list(self.PUBLIC))

    def test_a_public_address_of_this_computer_is_refused(self):
        code = (f"import dns from 'node:dns';import os from 'node:os';import {{syncBuiltinESMExports as sync}} from 'node:module';"
                f"dns.lookup=(h,o,cb)=>cb(null,[{{address:'8.8.8.8',family:4}}]);os.networkInterfaces=()=>({{x:[{{address:'8.8.8.8'}}]}});sync();"
                f"const {{makeResolver}}=await import({json.dumps(NET.as_uri())});"
                f"console.log(JSON.stringify(await makeResolver(false)('a.test').then(()=>'open',(e)=>e.message)))")
        self.assertIn("non-public address 8.8.8.8", node(code))
        self.assertIn("non-public address ::ffff:8.8.8.8", node(code.replace("address:'8.8.8.8',family:4", "address:'::ffff:8.8.8.8',family:6")))
        self.assertEqual(node(code.replace("address:'8.8.8.8',family:4", "address:'8.8.4.4',family:4")), "open")

    def test_allow_list_holds_host_and_port(self):
        urls = ["http://a.test/x", "https://B.test:8443/", "http://127.0.0.1:8001/"]
        code = (f"import {{buildAllowList as b}} from {json.dumps(NET.as_uri())};"
                f"console.log(JSON.stringify([...b({json.dumps(urls)},['c.test','d.test:8080','[::1]:81'])]))")
        self.assertEqual(sorted(node(code)), ["127.0.0.1:8001", "[::1]:81", "a.test:443", "a.test:80", "b.test:8443", "c.test:443", "c.test:80", "d.test:8080"])


# Loaded into node before render.mjs: names under .test are answered here, a different address each time.
FAKE_DNS = """const dns=require('dns'),fs=require('fs'),real=dns.lookup;let n=0;
dns.lookup=(host,options,done)=>{if(typeof options==='function'){done=options;options={}}
if(!host.endsWith('.test'))return real(host,options,done);
fs.appendFileSync(process.env.DNS_LOG,host+'\\n');
const seen=fs.readFileSync(process.env.DNS_LOG,'utf8').split('\\n').filter((h)=>h===host).length;
const address=seen===1?'127.0.0.1':'127.0.0.2';
process.nextTick(()=>options.all?done(null,[{address,family:4}]):done(null,address,4))};"""


class AddressCheckTest(unittest.TestCase):
    """A name that answers with a private address, then with another one (DNS rebinding)."""

    def setUp(self):
        need_browser()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "dns.cjs").write_text(FAKE_DNS)
        (self.dir / "dns.log").write_text("")
        self.server = serve()
        self.addCleanup(stop, self.server)
        self.tls = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.tls.close)
        self.addCleanup(self.tls.shutdown, socket.SHUT_RDWR)  # ends take_hello
        self.hello: list[bytes] = []
        threading.Thread(target=self.take_hello, daemon=True).start()
        self.port = self.server.server_address[1]
        self.urls = {"plain": f"http://plain.test:{self.port}/pics", "tls": f"https://tls.test:{self.tls.getsockname()[1]}/"}
        Handler.hosts.clear()

    def test_a_page_whose_files_got_lost_is_opened_once_more(self):
        site = f"http://127.0.0.1:{self.port}"
        Handler.opened.clear()
        _, facts = self.render({"once": f"{site}/broken-line", "always": f"{site}/always-lost", "limited": f"{site}/then-limited", "bare": f"{site}/then-bare", "whole": f"{site}/then-whole"}, "--allow-private")
        self.assertEqual(sorted(Handler.opened), ["/always-lost"] * 2 + ["/broken-line"] * 2 + ["/then-bare"] * 2 + ["/then-limited"] * 2 + ["/then-whole"] * 2)
        self.assertEqual(facts["limited"]["status"], 200)  # the good first visit is not lost to the limit our second one ran into
        self.assertEqual([x["url"] for x in facts["bare"]["not_loaded"]], [f"{site}/first-time-lost.js"])  # the second visit had the script but lost the styles
        self.assertTrue(all("net::ERR_" in facts[k]["reopened"] for k in facts), facts)
        self.assertNotIn(f"{site}/whole.css", [x["url"] for x in facts["whole"]["not_loaded"]])  # other names of a blocked and of a missing script on each visit cost nothing
        self.assertEqual(facts["once"]["not_loaded"], [])
        self.assertEqual([x["url"] for x in facts["always"]["not_loaded"]], [f"{site}/lost.css"])
        self.assertIn("net::ERR_", facts["always"]["failed_requests"][0]["why"])

    def take_hello(self):
        while True:
            try:
                conn, _ = self.tls.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(5)
                hello = b""  # a greeting can come in several pieces; a connection opened in advance says nothing
                with contextlib.suppress(OSError):
                    while b"tls.test" not in hello and (piece := conn.recv(8000)):
                        hello += piece
                if hello:
                    self.hello.append(hello)

    def render(self, urls, *args):
        return render(self.dir, urls, *args, NODE_OPTIONS=f"--require {self.dir / 'dns.cjs'}", DNS_LOG=str(self.dir / "dns.log"))

    def test_private_address_is_refused(self):
        result, facts = self.render({**self.urls, "literal": f"http://127.0.0.1:{self.port}/pics"})
        self.assertEqual(result.returncode, 3, result.stderr)
        for key, name in (("plain", "plain.test"), ("tls", "tls.test"), ("literal", "127.0.0.1")):
            self.assertIn(f"refused: {name} has the non-public address 127.0.0.1", facts[key].get("error", ""))
            self.assertFalse((self.dir / f"{key}.html").exists())
        self.assertEqual((Handler.hosts, self.hello), ([], []))

    def test_checked_address_is_the_one_used(self):
        with socket.create_server(("127.0.0.1", 0)) as closed:
            down = f"http://127.0.0.1:{closed.getsockname()[1]}/"
        _, facts = self.render({**self.urls, "down": down}, "--allow-private")
        self.assertEqual(sorted((self.dir / "dns.log").read_text().split()), ["plain.test", "tls.test"])
        self.assertEqual((facts["plain"]["status"], facts["plain"].get("error")), (200, None))
        self.assertEqual(Handler.hosts, [f"plain.test:{self.port}"] * 9)  # the page and its 8 pictures
        self.assertIn("ERR_EMPTY_RESPONSE", facts["down"].get("error", ""))  # no server there: not a page with status 502
        self.assertTrue(self.hello)
        self.assertTrue(all(b"tls.test" in h for h in self.hello))  # server name of the TLS handshake


def descendants(pid):
    parents = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            parents[int(stat.parent.name)] = int(stat.read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError):
            continue
    found = {pid}
    while more := {p for p, parent in parents.items() if parent in found} - found:
        found |= more
    return found - {pid}


def proc(pid, name):
    try:
        return Path(f"/proc/{pid}/{name}").read_text().replace("\0", " ")
    except OSError:
        return ""


def wait_for(check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := check():
            return got
        time.sleep(0.1)
    return None


class StopTest(unittest.TestCase):
    def setUp(self):
        need_browser()

    def start(self, tmp, server):
        """-> (running render.mjs, its browser processes) with a page open that never gets idle."""
        (Path(tmp) / "u.json").write_text(json.dumps([{"key": f"b{i}", "url": f"http://127.0.0.1:{server.server_address[1]}/busy"} for i in range(4)]))
        cmd = ["node", str(SCRIPT), "--in", f"{tmp}/u.json", "--out", f"{tmp}/out", "--concurrency", "2"]
        cmd += ["--allow-private"] if "--allow-private" in SCRIPT.read_text() else []
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "TMPDIR": f"{tmp}/tmp"})
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        self.assertTrue(wait_for(lambda: any("--type=renderer" in proc(d, "cmdline") for d in descendants(p.pid)), 30), "no renderer started")
        time.sleep(1)
        return p, descendants(p.pid)

    def test_signal_leaves_nothing_behind_and_sandbox_is_on(self):
        server = serve()
        self.addCleanup(stop, server)
        for sig, code in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "tmp").mkdir()
                p, browser = self.start(tmp, server)
                self.assertFalse([d for d in browser if "--no-sandbox" in proc(d, "cmdline")])
                renderers = [d for d in browser if "--type=renderer" in proc(d, "cmdline")]
                self.assertTrue(renderers)
                for d in renderers:
                    self.assertRegex(proc(d, "status"), r"Seccomp:\s+2")
                p.send_signal(sig)
                self.assertEqual(p.wait(timeout=15), code)
                self.assertTrue(wait_for(lambda ids=browser: not [d for d in ids if "chrome" in proc(d, "cmdline")], 5), "browser still runs")
                self.assertEqual(list((Path(tmp) / "tmp").iterdir()), [])


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        need_browser()
        cls.server, cls.third = serve(), serve()
        Handler.third_port = cls.third.server_address[1]
        cls.tmp = tempfile.TemporaryDirectory()
        out = Path(cls.tmp.name)
        base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        keys = ["js", "hidden", "overlay", "history", "mutate", "redirect", "third", "wide", "table", "images", "phone", "data", "ports", "write", "many", "heavy", "big", "hang", "busy"]
        cls.result, _ = render(out, {k: f"{base}/{k}" for k in keys}, "--allow-private")
        print("\n" + cls.result.stdout + cls.result.stderr)
        cls.base, cls.out = base, out

    @classmethod
    def tearDownClass(cls):
        stop(cls.server)
        stop(cls.third)
        cls.tmp.cleanup()

    def data(self, key):
        return json.loads((self.out / f"{key}.json").read_text())

    def test_exit_3_and_failures_do_not_stop_the_rest(self):
        self.assertEqual(self.result.returncode, 3, self.result.stderr)
        for key in ("hang", "busy", "big", "heavy"):
            self.assertIn("error", self.data(key))
        for key in ("js", "hidden", "overlay", "history", "mutate", "redirect", "third", "wide", "table", "images", "phone", "data", "ports", "write", "many"):
            self.assertNotIn("error", self.data(key), key)

    def test_content_after_js(self):
        d = self.data("js")
        self.assertEqual(d["status"], 200)
        self.assertEqual(d["h1"], ["Rendered by script"])
        self.assertIn("Only after JS", d["main_text"])
        self.assertEqual(d["links"], [{"href": f"{self.base}/x", "text": "More", "rel": "nofollow"}])
        self.assertIn("Rendered by script</h1>", (self.out / "js.html").read_text())

    def test_lines_are_tied_to_the_file_they_came_from(self):
        d = self.data("data")
        self.assertIn("Words the page wrote by itself", d["main_text"])
        self.assertEqual(d["data_lines"], {f"{self.base}/list.json": ["Żytni chleb na zakwasie for 4 EUR", "Plum cake for 4 EUR"], f"{self.base}/count": []})

    def test_content_gone_on_a_phone(self):
        lost = self.data("phone")["desktop_only"]
        self.assertEqual([(i["selector"], i["tag"], i["words"]) for i in lost], [("table.terms", "table", 8)], lost)
        self.assertEqual(self.data("hidden")["desktop_only"], [])

    def test_hidden_text(self):
        items = self.data("hidden")["hidden_text"]
        bad = {(i["reason"], i["text"]) for i in items if not i["in_widget"]}
        self.assertEqual(bad, {("same-color", SPAM), ("font-size-0", "tiny invisible keywords"), ("covered", "Buried sentence here")})
        ok = " | ".join(i["text"] for i in items if i["in_widget"])
        for text in ("Skip to content", "Opens in a new window", "We deliver on weekdays.", "Thirty days."):
            self.assertIn(text, ok)

    def test_overlay_on_load(self):
        overlays = self.data("overlay")["overlays"]
        self.assertEqual(len(overlays), 1, overlays)
        self.assertEqual((overlays[0]["at"], overlays[0]["looks_like"], overlays[0]["selector"]), ("load", "promo", "#promo"))
        self.assertGreater(overlays[0]["coverage"], 0.95)
        self.assertEqual(self.data("overlay")["hidden_text"], [])
        self.assertEqual(self.data("js")["overlays"], [])

    def test_sideways_scroll_names_the_element_that_causes_it(self):
        narrow = self.data("wide")["narrow"]
        self.assertGreater(narrow["scroll_width"], 400)
        self.assertTrue(narrow["element"].startswith("h1.long:"), narrow)
        self.assertTrue(self.data("table")["narrow"]["element"].startswith("table.prices:"))
        self.assertNotIn("data-seo-off", (self.out / "wide.html").read_text())
        self.assertEqual(self.data("js")["narrow"]["element"], "")

    def test_pictures_loaded_only_by_scrolling(self):
        self.assertEqual([(i["data_src"], i["alt"]) for i in self.data("images")["images_no_src"]], [("/late.jpg", "Late loaf")])
        self.assertEqual(self.data("js")["images_no_src"], [])

    def test_history(self):
        self.assertEqual(self.data("history")["history"], {"pushed_on_load": True, "popstate_handler": True, "replaced": False})
        self.assertFalse(self.data("js")["history"]["pushed_on_load"])

    def test_title_canonical_and_redirect(self):
        d = self.data("mutate")
        self.assertEqual((d["title"], d["canonical"]), ("Changed by JS", [f"{self.base}/mutate", f"{self.base}/other"]))
        self.assertEqual(self.data("redirect")["final_url"], f"{self.base}/js")

    def test_third_party_and_form_submit_are_blocked(self):
        self.assertEqual(Handler.third_hits, [])
        self.assertNotIn("/send", Handler.posts)
        self.assertEqual(self.data("third")["blocked_hosts"], [f"localhost:{self.third.server_address[1]}"])

    def test_other_port_of_the_same_host_is_blocked(self):
        self.assertEqual([p for p in Handler.third_hits if p.startswith("/port")], [])
        self.assertEqual(self.data("ports")["blocked_hosts"], [f"127.0.0.1:{self.third.server_address[1]}"])

    def test_scripts_can_only_read(self):
        self.assertEqual([p for p in Handler.posts if p.startswith("/w-")], [])
        sent = {(i["method"], i["url"].removeprefix(self.base)) for i in self.data("write")["blocked_requests"]}
        self.assertLessEqual({("POST", "/w-fetch"), ("PUT", "/w-keep"), ("POST", "/w-beacon"), ("DELETE", "/w-xhr"), ("POST", "/w-worker")}, sent)
        self.assertEqual(self.data("write")["title"], "undefined")  # a SharedWorker would send over https unseen
        self.assertEqual(self.data("js")["blocked_requests"], [])

    def test_large_dom_is_cut_and_reported(self):
        d = self.data("big")
        self.assertIn("page too large: the DOM has 200", d["error"])
        self.assertEqual(d["truncated"], ["html"])
        self.assertEqual((self.out / "big.html").stat().st_size, 5_000_000)

    def test_too_many_facts_are_an_error(self):
        d = self.data("heavy")
        self.assertIn("facts of the page are larger than 5000000 characters", d["error"])
        self.assertNotIn("links", d)

    def test_cut_fact_lists_are_named(self):
        d = self.data("many")
        self.assertEqual(d["truncated"], ["data_lines", "data_requests", "links", "title"], (d["console_errors"][:2], d["failed_requests"][:2]))
        self.assertEqual((len(d["links"]), len(d["links"][0]["href"]), len(d["title"]), len(d["data_requests"])), (3000, 2000, 2000, 100))
        self.assertEqual(self.data("js")["truncated"], [])


if __name__ == "__main__":
    unittest.main()
