function renderManualSmsTools() {
  return `
    <div class="roxy-workspace-box" id="manualSmsTools" style="margin-top:14px;">
      <div>
        <b>Manual SMS API</b>
        <div class="hint">服务地址已固定。输入账户专属 API Key 后保存并启用，即可用于取号、收码和释放号码。</div>
      </div>
      <div class="action-cell">
        <button class="btn primary" type="button" id="btnSetupManualSms">保存密钥并启用</button>
        <button class="btn" type="button" id="btnRefreshManualSmsBalance">刷新余额</button>
      </div>
      <div id="manualSmsBalanceStatus" class="muted" style="font-size:12px;">尚未查询余额</div>
    </div>
  `;
}

function manualSmsKeyValue() {
  const input = document.querySelector('#tab-config [data-key="MANUAL_SMS_API_KEY"]');
  return input ? String(input.value || '').trim() : '';
}

function formatManualSmsBalance(summary) {
  const s = summary && typeof summary === 'object' ? summary : {};
  const labels = [
    ['available', '可用额度'],
    ['remaining', '剩余额度'],
    ['total', '总额度'],
    ['used', '已使用'],
    ['reserved', '已预留'],
    ['active_leases', '活动租约'],
  ];
  const parts = labels
    .filter(([key]) => s[key] !== undefined && s[key] !== null && String(s[key]) !== '')
    .map(([key, label]) => `${label}: ${s[key]}`);
  return parts.length ? parts.join(' · ') : '连接成功，接口未返回可识别的额度字段';
}

function paintManualSmsBalance(summary, message = '') {
  const status = document.getElementById('manualSmsBalanceStatus');
  if (!status) return;
  const prefix = message ? `${message} · ` : '';
  status.innerHTML = `<span style="color:var(--green);">${esc(prefix + formatManualSmsBalance(summary))}</span>`;
}

async function setupManualSms() {
  const key = manualSmsKeyValue();
  const button = document.getElementById('btnSetupManualSms');
  const status = document.getElementById('manualSmsBalanceStatus');
  if (!key) {
    if (status) status.innerHTML = '<span style="color:var(--red);">请先输入 API 密钥</span>';
    return;
  }
  if (button) button.disabled = true;
  if (status) status.textContent = '正在保存密钥并查询余额...';
  try {
    const result = await api('/api/sms/manual/setup', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({api_key: key}),
    });
    const keyField = CONFIG.find(f => f.key === 'MANUAL_SMS_API_KEY');
    const providerField = CONFIG.find(f => f.key === 'SMS_PROVIDER');
    if (keyField) keyField.value = key;
    if (providerField) providerField.value = 'manual';
    delete CONFIG_PENDING_UPDATES.MANUAL_SMS_API_KEY;
    delete CONFIG_PENDING_UPDATES.SMS_PROVIDER;
    document.querySelectorAll('#tab-config [data-key="SMS_PROVIDER"]').forEach(el => { el.value = 'manual'; });
    paintManualSmsBalance(result.summary, result.message || '已保存并启用');
    showToast('Manual SMS API 已保存并启用');
  } catch (error) {
    if (status) status.innerHTML = `<span style="color:var(--red);">设置失败：${esc(error.message)}</span>`;
  } finally {
    if (button) button.disabled = false;
  }
}

async function refreshManualSmsBalance() {
  const button = document.getElementById('btnRefreshManualSmsBalance');
  const status = document.getElementById('manualSmsBalanceStatus');
  if (button) button.disabled = true;
  if (status) status.textContent = '正在查询余额...';
  try {
    const result = await api('/api/sms/manual/balance');
    paintManualSmsBalance(result.summary);
  } catch (error) {
    if (status) status.innerHTML = `<span style="color:var(--red);">查询失败：${esc(error.message)}</span>`;
  } finally {
    if (button) button.disabled = false;
  }
}

function bindManualSmsTools() {
  const setup = document.getElementById('btnSetupManualSms');
  const balance = document.getElementById('btnRefreshManualSmsBalance');
  if (setup && !setup.dataset.bound) {
    setup.dataset.bound = '1';
    setup.addEventListener('click', setupManualSms);
  }
  if (balance && !balance.dataset.bound) {
    balance.dataset.bound = '1';
    balance.addEventListener('click', refreshManualSmsBalance);
  }
}
