// Lab approximation of Core Web Vitals in a real browser tab (no API key).
// Paste as the function body of a browser "evaluate" tool AFTER the page loaded,
// e.g. Playwright MCP browser_evaluate. Field data (CrUX) is what Google uses;
// this is only a lab hint. INP needs real interactions, so it is not measured.
// Thresholds (good): LCP <= 2500 ms, CLS <= 0.1, INP <= 200 ms.
async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  let lcp = null;
  let cls = 0;
  new PerformanceObserver((l) => {
    for (const e of l.getEntries()) lcp = e.renderTime || e.loadTime || e.startTime;
  }).observe({ type: "largest-contentful-paint", buffered: true });
  new PerformanceObserver((l) => {
    for (const e of l.getEntries()) if (!e.hadRecentInput) cls += e.value;
  }).observe({ type: "layout-shift", buffered: true });
  await wait(3000);
  const nav = performance.getEntriesByType("navigation")[0] || {};
  const res = performance.getEntriesByType("resource");
  return {
    url: location.href,
    lcp_ms: lcp && Math.round(lcp),
    cls: Math.round(cls * 1000) / 1000,
    ttfb_ms: Math.round(nav.responseStart || 0),
    dom_content_loaded_ms: Math.round(nav.domContentLoadedEventEnd || 0),
    load_ms: Math.round(nav.loadEventEnd || 0),
    requests: res.length,
    transfer_kb: Math.round(res.reduce((s, r) => s + (r.transferSize || 0), 0) / 1024),
    verdict: {
      lcp: lcp == null ? "n/a" : lcp <= 2500 ? "good" : lcp <= 4000 ? "needs improvement" : "poor",
      cls: cls <= 0.1 ? "good" : cls <= 0.25 ? "needs improvement" : "poor",
    },
  };
}
