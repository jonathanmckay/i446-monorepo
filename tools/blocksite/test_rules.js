// node tools/blocksite/test_rules.js
// The rule set and the manifest agree, and the rules match what they should.
// Matching is a small model of declarativeNetRequest (requestDomains = the
// host or a subdomain; "||host/path^" = domain anchor + separator); the real
// check is check_redirect.py, which loads the extension into Chromium.
const assert = require("assert");
const { TARGET, DOMAINS, URL_FILTERS, buildRules } = require("./background.js");
const manifest = require("./manifest.json");

const rules = buildRules();
assert.strictEqual(rules.length, DOMAINS.length + URL_FILTERS.length);
assert.deepStrictEqual(rules.map((r) => r.id), rules.map((_, i) => i + 1), "ids are 1..n, unique");
for (const r of rules) {
  assert.deepStrictEqual(r.action, { type: "redirect", redirect: { url: TARGET } });
  assert.deepStrictEqual(r.condition.resourceTypes, ["main_frame"]);
}
assert.deepStrictEqual(DOMAINS, ["techmeme.com", "economist.com", "theverge.com", "memeorandum.com", "io9.com", "engadget.com"]);

function matches(rule, url) {
  const u = new URL(url), c = rule.condition;
  if (c.requestDomains) return c.requestDomains.some((d) => u.hostname === d || u.hostname.endsWith("." + d));
  const m = /^\|\|([^/^]+)(\/[^^]*)\^$/.exec(c.urlFilter);
  assert.ok(m, "unmodelled urlFilter " + c.urlFilter);
  if (!(u.hostname === m[1] || u.hostname.endsWith("." + m[1]))) return false;
  const rest = u.pathname + u.search + u.hash;
  return rest.startsWith(m[2]) && (rest.length === m[2].length || /[^A-Za-z0-9_.%-]/.test(rest[m[2].length]));
}
const redirected = (url) => rules.some((r) => matches(r, url));

for (const url of [
  "https://www.economist.com/", "https://economist.com/the-world-in-brief",
  "https://www.theverge.com/tech/1063999/a-story", "https://theverge.com/",
  "https://www.techmeme.com/", "https://techmeme.com/river",
  "https://www.memeorandum.com/", "http://memeorandum.com/",
  "https://io9.com/", "https://gizmodo.com/io9", "https://gizmodo.com/io9/", "https://www.gizmodo.com/io9?x=1",
  "https://www.engadget.com/", "https://engadget.com/gaming/",
]) assert.ok(redirected(url), "should redirect: " + url);

for (const url of [
  "http://ix:5558/jmreads", "https://gizmodo.com/", "https://gizmodo.com/io9-something-else", "https://gizmodo.com/tech",
  "https://news.ycombinator.com/", "https://www.nottheverge.com/", "https://example.com/?u=theverge.com",
]) assert.ok(!redirected(url), "should not redirect: " + url);

// Every rule's site is covered by a host permission (a redirect needs one).
const hosts = manifest.host_permissions.map((p) => /^\*:\/\/\*\.([^/]+)\/\*$/.exec(p)[1]);
for (const d of DOMAINS) assert.ok(hosts.includes(d), "no host permission for " + d);
for (const f of URL_FILTERS) assert.ok(hosts.includes(/^\|\|([^/^]+)/.exec(f)[1]), "no host permission for " + f);
assert.ok(!hosts.includes("ix"), "the target needs no host permission");
assert.strictEqual(manifest.manifest_version, 3);

console.log(`ok: ${rules.length} rules, ${hosts.length} host permissions`);
