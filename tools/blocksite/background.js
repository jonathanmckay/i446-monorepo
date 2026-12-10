// Daytime block: redirect distraction sites to jm-reads between START and END (local time).
const TARGET = "http://ix:5558/jmreads";
const DOMAINS = ["techmeme.com", "economist.com", "theverge.com"];
const START_HOUR = 7;   // 07:00 inclusive
const END_HOUR = 20;    // 20:00 exclusive

const RULES = DOMAINS.map((d, i) => ({
  id: i + 1,
  priority: 1,
  action: { type: "redirect", redirect: { url: TARGET } },
  condition: { requestDomains: [d], resourceTypes: ["main_frame"] },
}));

function daytime(now = new Date()) {
  const h = now.getHours();
  return h >= START_HOUR && h < END_HOUR;
}

async function sync() {
  const removeRuleIds = RULES.map((r) => r.id);
  await chrome.declarativeNetRequest.updateDynamicRules({
    removeRuleIds,
    addRules: daytime() ? RULES : [],
  });
}

chrome.runtime.onInstalled.addListener(sync);
chrome.runtime.onStartup.addListener(sync);
chrome.alarms.create("blocksite-tick", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((a) => a.name === "blocksite-tick" && sync());
sync();
