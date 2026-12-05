/* Loomind 助手: 全局浮动对话面板 (零依赖、无构建)。
 *
 * 静态骨架在 index.html (#assistant-launcher / #assistant-panel), 本文件只负责
 * 事件接线与消息渲染。顶层只定义函数 + 注册 DOMContentLoaded, 不碰 DOM ——
 * scripts/ui_audit.js / ui_render_check.js 会在假 document 里加载全部脚本,
 * 顶层读 DOM 会让它们整体崩溃。
 *
 * 协议: POST /api/assistant/chat 返回 {reply, pending, warnings, tool_results};
 * 写动作只在 pending 里, 用户点确认才 POST /api/assistant/confirm。
 */

const ASST_QUICK = [
  'asst.quick.courses',
  'asst.quick.knowledge',
  'asst.quick.addCourse',
  'asst.quick.review',
  'asst.quick.schedule'
];

const ASSISTANT = {
  open: false,
  wide: false,
  busy: false,
  mode: 'confirm',
  status: null,
  messages: [],
  quickRendered: ''
};

function assistantPanel() { return document.getElementById('assistant-panel'); }
function assistantLauncher() { return document.getElementById('assistant-launcher'); }
function assistantList() { return document.getElementById('asst-messages'); }
function assistantInput() { return document.getElementById('asst-input'); }

function assistantBoot() {
  document.addEventListener('click', assistantClick);
  const form = document.getElementById('asst-form');
  if (form) form.addEventListener('submit', (ev) => {
    ev.preventDefault();
    const input = assistantInput();
    if (input) assistantSend(input.value);
  });
  const mode = document.getElementById('asst-mode');
  if (mode) {
    mode.addEventListener('change', () => { ASSISTANT.mode = mode.value || 'confirm'; });
  }
  assistantRenderQuick();
  assistantRenderMessages();
  void assistantLoadStatus();
}

async function assistantLoadStatus() {
  try {
    ASSISTANT.status = await api('/assistant/status');
  } catch (err) {
    ASSISTANT.status = { enabled: false, reason: String((err && err.message) || err) };
  }
  const el = document.getElementById('asst-status');
  if (el) {
    const s = ASSISTANT.status || {};
    el.textContent = s.enabled
      ? t('asst.statusOn', { model: s.model || '?' })
      : t('asst.statusOff');
    el.setAttribute('title', s.enabled ? String(s.model || '') : String(s.reason || ''));
  }
}

function assistantClick(ev) {
  const target = ev && ev.target;
  const node = target && target.closest ? target.closest('[data-asst]') : null;
  if (!node) return;
  const action = node.getAttribute('data-asst');
  if (action === 'toggle') { assistantToggle(!ASSISTANT.open); return; }
  if (action === 'close') { assistantToggle(false); return; }
  if (action === 'help') {
    assistantPushSystem(t('asst.help'));
    return;
  }
  if (action === 'expand') {
    ASSISTANT.wide = !ASSISTANT.wide;
    const panel = assistantPanel();
    if (panel) panel.classList.toggle('asst-panel-wide', ASSISTANT.wide);
    return;
  }
  if (action === 'prompt') {
    assistantSend(node.getAttribute('data-asst-prompt') || '');
    return;
  }
  if (action === 'confirm' || action === 'cancel') {
    const card = node.closest ? node.closest('[data-token]') : null;
    const token = card ? card.getAttribute('data-token') : '';
    if (token) void assistantResolve(token, action === 'confirm');
  }
}

function assistantToggle(open) {
  ASSISTANT.open = !!open;
  const panel = assistantPanel();
  const launcher = assistantLauncher();
  if (panel) panel.hidden = !ASSISTANT.open;
  if (launcher) launcher.setAttribute('aria-expanded', ASSISTANT.open ? 'true' : 'false');
  if (ASSISTANT.open) {
    if (!ASSISTANT.status) void assistantLoadStatus();
    const input = assistantInput();
    if (input) input.focus();
    assistantScroll();
  }
}

function assistantScroll() {
  const list = assistantList();
  if (list) list.scrollTop = list.scrollHeight;
}

function assistantRenderQuick() {
  const host = document.getElementById('asst-quick');
  if (!host) return;
  const key = ASSISTANT.quickRendered = ASST_QUICK.join('|') + '|' + state.lang;
  if (host.dataset && host.dataset.rendered === key) return;
  host.innerHTML = ASST_QUICK.map((label) =>
    '<button type="button" class="asst-quick-btn" data-asst="prompt" ' +
    'data-asst-prompt="' + esc(t(label)) + '">' + esc(t(label)) + '</button>'
  ).join('');
  if (host.dataset) host.dataset.rendered = key;
}

function assistantHistory() {
  return ASSISTANT.messages
    .filter((m) => m.role === 'user' || m.role === 'assistant')
    .slice(-10)
    .map((m) => ({ role: m.role, content: String(m.text || '').slice(0, 2000) }));
}

function assistantSetBusy(busy) {
  const btn = document.getElementById('asst-send');
  if (btn) btn.disabled = !!busy;
  const input = assistantInput();
  if (input) input.disabled = !!busy;
}

async function assistantSend(raw) {
  const text = String(raw || '').trim();
  if (!text || ASSISTANT.busy) return;
  ASSISTANT.busy = true;
  const input = assistantInput();
  if (input) {
    input.value = '';
    input.focus();
  }
  ASSISTANT.messages.push({ role: 'user', text: text });
  ASSISTANT.messages.push({ role: 'assistant', text: '', thinking: true });
  assistantSetBusy(true);
  assistantRenderMessages();
  try {
    const data = await api('/assistant/chat', {
      method: 'POST',
      body: {
        message: text,
        history: assistantHistory().slice(0, -2),
        course_id: state.courseId || null,
        mode: ASSISTANT.mode
      }
    });
    const warnings = Array.isArray(data.warnings) ? data.warnings.slice() : [];
    const queries = Array.isArray(data.tool_results) ? data.tool_results.length : 0;
    ASSISTANT.messages.pop();
    ASSISTANT.messages.push({
      role: 'assistant',
      text: String(data.reply || ''),
      pending: Array.isArray(data.pending) ? data.pending : [],
      warnings: warnings,
      queries: queries
    });
  } catch (err) {
    ASSISTANT.messages.pop();
    ASSISTANT.messages.push({
      role: 'assistant',
      text: t('asst.error'),
      warnings: [String((err && err.message) || err)]
    });
  } finally {
    ASSISTANT.busy = false;
    assistantSetBusy(false);
    assistantRenderMessages();
  }
}

async function assistantResolve(token, approve) {
  try {
    const data = await api('/assistant/confirm', {
      method: 'POST',
      body: { token: token, approve: !!approve }
    });
    for (const msg of ASSISTANT.messages) {
      for (const pending of (msg.pending || [])) {
        if (pending.token === token) {
          pending.status = data.status;
          pending.error = data.error || '';
        }
      }
    }
    assistantRenderMessages();
    if (data.status === 'executed') toast(t('asst.toast.executed'));
    else if (data.status === 'rejected') toast(t('asst.toast.rejected'));
    else toast(t('asst.toast.failed'), 'bad');
    // 助手刚写入的若是日程, 而用户正停在日程页 —— 不重绘的话他看到的还是
    // 写之前那一屏 (会以为没成功)。只针对日程: 别的页面有各自的刷新路径,
    // 在这里统一 route() 会把用户正在填的表单冲掉。
    if (data.status === 'executed' &&
        String(window.location.hash || '').indexOf('#/schedule') === 0) {
      await route();
    }
  } catch (err) {
    toast(t('asst.toast.failed'), 'bad');
    assistantPushSystem(String((err && err.message) || err));
  }
}

function assistantPushSystem(text) {
  ASSISTANT.messages.push({ role: 'system', text: String(text || '') });
  assistantRenderMessages();
}

function assistantPendingHTML(item) {
  const token = esc(String(item.token || ''));
  const summary = esc(String(item.summary || item.action || ''));
  const why = item.why ? '<p class="asst-pending-why">' + esc(String(item.why)) + '</p>' : '';
  let tail;
  if (item.status === 'executed') tail = '<p class="asst-pending-done">' + esc(t('asst.done.executed')) + '</p>';
  else if (item.status === 'rejected') tail = '<p class="asst-pending-done">' + esc(t('asst.done.rejected')) + '</p>';
  else if (item.status === 'failed') {
    tail = '<p class="asst-pending-done asst-pending-error">' + esc(t('asst.done.failed')) +
      ' ' + esc(String(item.error || '')) + '</p>';
  } else {
    tail = '<div class="asst-pending-actions">' +
      '<button type="button" class="asst-confirm-btn" data-asst="confirm">' + esc(t('asst.confirm')) + '</button>' +
      '<button type="button" class="asst-cancel-btn" data-asst="cancel">' + esc(t('asst.cancel')) + '</button>' +
      '</div>';
  }
  return '<div class="asst-pending" data-token="' + token + '">' +
    '<span class="asst-pending-label">' + esc(t('asst.pending.title')) + '</span>' +
    '<code class="asst-pending-code">' + summary + '</code>' + why + tail + '</div>';
}

function assistantMessageHTML(msg) {
  if (msg.role === 'user') {
    return '<div class="asst-msg asst-msg-user"><p>' + esc(String(msg.text || '')) + '</p></div>';
  }
  if (msg.role === 'system') {
    return '<div class="asst-msg asst-msg-system"><p>' + esc(String(msg.text || '')) + '</p></div>';
  }
  if (msg.thinking) {
    return '<div class="asst-msg asst-msg-bot"><p class="asst-thinking">' +
      esc(t('asst.thinking')) + '</p></div>';
  }
  let html = '<div class="asst-msg asst-msg-bot"><p class="asst-reply">' +
    esc(String(msg.text || '')) + '</p>';
  if (msg.queries) {
    html += '<p class="asst-meta">' + esc(t('asst.queried', { n: msg.queries })) + '</p>';
  }
  for (const item of (msg.pending || [])) html += assistantPendingHTML(item);
  for (const warning of (msg.warnings || [])) {
    html += '<p class="asst-warning">' + esc(String(warning)) + '</p>';
  }
  return html + '</div>';
}

function assistantRenderMessages() {
  const list = assistantList();
  if (!list) return;
  if (!ASSISTANT.messages.length) {
    list.innerHTML = '<div class="asst-empty"><p>' + esc(t('asst.intro')) + '</p></div>';
  } else {
    list.innerHTML = ASSISTANT.messages.map(assistantMessageHTML).join('');
  }
  assistantScroll();
  assistantRenderQuick();
}

window.addEventListener('DOMContentLoaded', assistantBoot);
