// Redirect distraction sites to jm-reads, all day.
const TARGET = "http://ix:5558/jmreads";
const DOMAINS = ["techmeme.com", "economist.com", "theverge.com"];

const RULES = DOMAINS.map((d, i) => ({
  id: i + 1,
  priority: 1,
  action: { type: "redirect", redirect: { url: TARGET } },
  condition: { requestDomains: [d], resourceTypes: ["main_frame"] },
}));

async function sync() {
  await chrome.declarativeNetRequest.updateDynamicRules({
    removeRuleIds: RULES.map((r) => r.id),
    addRules: RULES,
  });
}

chrome.runtime.onInstalled.addListener(sync);
chrome.runtime.onStartup.addListener(sync);
sync();
