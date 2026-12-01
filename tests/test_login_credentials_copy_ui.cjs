const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function harness(template, selected, values, clipboardOk = true) {
  const source = fs.readFileSync(`webui/templates/${template}`, 'utf8').replace(/\r\n/g, '\n');
  const helper = source.match(/async function fetchAccountSecrets\(ids, field\) \{[\s\S]*?\n\}/)[0];
  const action = source.match(/async function copySelectedAccountLoginCredentials\(\) \{[\s\S]*?\n\}/)[0];
  assert.ok(source.includes('邮箱----密码----2FA密钥'));
  assert.ok(source.includes('data-account-copy-secret="login_credentials"'));
  const copied = [], toasts = [], requests = [];
  const context = vm.createContext({
    ACCOUNT_SELECTED: new Set(selected),
    async api(url, opts) { requests.push([url, JSON.parse(opts.body)]); return {values: values.map(value => ({value}))}; },
    async copyText(value) { copied.push(value); return clipboardOk; },
    showToast(value) { toasts.push(value); },
  });
  vm.runInContext(helper + '\n' + action, context);
  return {copied, toasts, requests, run: () => vm.runInContext('copySelectedAccountLoginCredentials()', context)};
}

(async () => {
  for (const template of ['index.html', 'index_legacy.html']) {
    const source = fs.readFileSync(`webui/templates/${template}`, 'utf8').replace(/\r\n/g, '\n');
    const copySource = source.match(/async function copyText\(text\) \{[\s\S]*?\n\}/)[0];
    let removed = false;
    const clipboardContext = vm.createContext({
      navigator: {}, window: {isSecureContext: false}, showToast() {},
      document: {body: {appendChild() {}}, execCommand: () => false,
        createElement: () => ({style: {}, select() {}, remove() { removed = true; }})},
    });
    vm.runInContext(copySource, clipboardContext);
    assert.equal(await clipboardContext.copyText('sample'), false);
    assert.equal(removed, true);
    const h = harness(template, [1, 2, 3], ['a@example.test----pw1----KEY1', 'c@example.test----pw3----KEY3']);
    await h.run();
    assert.equal(h.copied[0], 'a@example.test----pw1----KEY1\nc@example.test----pw3----KEY3');
    assert.deepEqual(h.requests[0], ['/api/accounts/secret-bulk', {account_ids: [1, 2, 3], field: 'login_credentials'}]);
    assert.match(h.toasts.at(-1), /已复制 2.*跳过 1/);
    const empty = harness(template, [], []);
    await empty.run(); assert.equal(empty.requests.length, 0); assert.equal(empty.copied.length, 0);
    const missing = harness(template, [1], []);
    await missing.run(); assert.equal(missing.copied.length, 0); assert.match(missing.toasts.at(-1), /开启 2FA/);
    const failure = harness(template, [1], ['a----pw----KEY'], false);
    await failure.run(); assert.ok(!failure.toasts.some(t => t.includes('已复制')));
  }
  console.log('Login credential copy UI: both layouts passed (format, batch, skip, empty, clipboard failure).');
})().catch(error => { console.error(error); process.exitCode = 1; });
