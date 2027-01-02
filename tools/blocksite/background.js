// Redirect distraction sites to jm-reads, all day.
//
// The extension has no notion of Chrome profiles: it is loaded unpacked into
// each profile that should have it (i9, m5x2, jbm on Straylight), and every
// profile that loads it gets the same rules.
//
// 2027-01-02, JM: "Economist, verge, techmeme, memorandum, io9, egadget all
// lead to jm reads". memorandum = memeorandum.com, egadget = engadget.com.
// A host permission in manifest.json is needed for every site named here.
const TARGET = "http://ix:5558/jmreads";
// Whole sites, subdomains included.
const DOMAINS = ["techmeme.com", "economist.com", "theverge.com", "memeorandum.com", "io9.com", "engadget.com"];
// Parts of a site. io9.com is a 301 to gizmodo.com/io9 (checked 2027-01-02):
// the io9 front is redirected, the rest of Gizmodo is not. `^` ends the path
// segment, so /io9, /io9/ and /io9?x match and /io9-something does not.
// io9's articles live at gizmodo.com/<slug>, indistinguishable from
// Gizmodo's own, and stay reachable by direct link.
const URL_FILTERS = ["||gizmodo.com/io9^"];

function buildRules() {
  const rule = (condition, i) => ({
    id: i + 1,
    priority: 1,
    action: { type: "redirect", redirect: { url: TARGET } },
    condition: { ...condition, resourceTypes: ["main_frame"] },
  });
  return [
    ...DOMAINS.map((d) => ({ requestDomains: [d] })),
    ...URL_FILTERS.map((f) => ({ urlFilter: f })),
  ].map(rule);
}

// Replace whatever an earlier version installed. Runs are chained: install,
// startup and worker wake-up all call sync(), and two overlapping updates
// would each try to add the same rule ids.
let queue = Promise.resolve();
function sync() {
  queue = queue.then(async () => {
    const rules = buildRules();
    const old = await chrome.declarativeNetRequest.getDynamicRules();
    await chrome.declarativeNetRequest.updateDynamicRules({
      removeRuleIds: [...new Set([...old.map((r) => r.id), ...rules.map((r) => r.id)])],
      addRules: rules,
    });
  }).catch((e) => console.error("blocksite sync failed", e));
  return queue;
}

if (typeof chrome !== "undefined" && chrome.declarativeNetRequest) {
  chrome.runtime.onInstalled.addListener(sync);
  chrome.runtime.onStartup.addListener(sync);
  sync();
}

// For the node test (test_rules.js); a service worker has no `module`.
if (typeof module !== "undefined") module.exports = { TARGET, DOMAINS, URL_FILTERS, buildRules };
