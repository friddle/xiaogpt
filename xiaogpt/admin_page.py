"""Self-contained console page; every asset is served by the NAS process."""

PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>XiaoGPT 后台</title>
  <style nonce="__CSP_NONCE__">
    :root { color-scheme: dark; font-family: system-ui, -apple-system, "Noto Sans CJK SC", sans-serif; }
    * { box-sizing: border-box; }
    body { margin: 0; background: #0b1322; color: #e6ebf5; line-height: 1.55; }
    .wrap { max-width: 1100px; margin: auto; padding: 28px 20px 60px; }
    header { display: flex; justify-content: space-between; align-items: end; gap: 16px; margin-bottom: 28px; }
    h1 { margin: 0; font-size: 28px; letter-spacing: .02em; }
    h2 { margin: 0 0 16px; font-size: 18px; }
    .muted { color: #9eabc1; font-size: 13px; }
    .eyebrow { color: #7fb6ff; font-size: 12px; letter-spacing: .13em; font-weight: 700; margin-bottom: 5px; }
    .grid { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(290px, 1fr); gap: 18px; }
    .card { border: 1px solid #263650; border-radius: 18px; background: #131f32; padding: 22px; box-shadow: 0 12px 32px #0002; }
    .chat-card { grid-row: span 2; display: flex; flex-direction: column; min-height: 530px; }
    .chat-log { flex: 1; overflow-y: auto; min-height: 250px; max-height: 450px; padding: 8px 0 18px; }
    .bubble { max-width: 88%; padding: 11px 14px; margin: 12px 0; border-radius: 14px; white-space: pre-wrap; word-break: break-word; }
    .bubble.user { background: #2459a2; margin-left: auto; border-bottom-right-radius: 4px; }
    .bubble.assistant { background: #26354b; border-bottom-left-radius: 4px; }
    .composer { border-top: 1px solid #263650; padding-top: 17px; }
    textarea { width: 100%; min-height: 94px; resize: vertical; border: 1px solid #3a4e6e; background: #0d1727; color: #e6ebf5; border-radius: 10px; padding: 12px; font: inherit; outline: none; }
    textarea:focus { border-color: #78b5ff; }
    .actions { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-top: 10px; }
    button { appearance: none; border: 0; border-radius: 9px; background: #6bb2ff; color: #071727; padding: 10px 18px; font-weight: 700; cursor: pointer; }
    button:disabled { opacity: .5; cursor: wait; }
    .status-grid { display: grid; grid-template-columns: 1fr auto; gap: 10px 12px; align-items: center; }
    .badge { font-size: 12px; border-radius: 99px; padding: 3px 9px; background: #344054; color: #dce5f3; white-space: nowrap; }
    .badge.ok { background: #154d3b; color: #9be4c2; }
    .badge.warn { background: #665024; color: #ffe4a7; }
    .section-title { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
    .recent-list { max-height: 310px; overflow: auto; }
    .recent-item { padding: 13px 0; border-top: 1px solid #263650; }
    .recent-item:first-child { border-top: 0; }
    .recent-meta { color: #9eabc1; font-size: 12px; margin-bottom: 5px; }
    .recent-q, .recent-a { white-space: pre-wrap; word-break: break-word; font-size: 13px; }
    .recent-q { font-weight: 650; }
    .recent-a { color: #c3cfdf; margin-top: 5px; }
    #notice { min-height: 20px; color: #ffcf91; }
    @media (max-width: 760px) { .grid { grid-template-columns: 1fr; } .chat-card { grid-row: auto; } header { align-items: start; flex-direction: column; } }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div><div class="eyebrow">PRIVATE CONSOLE</div><h1>小爱对话后台</h1></div>
      <div class="muted">仅在已授权的私有网络中使用 · 对话记录仅保存在 NAS</div>
    </header>
    <main class="grid">
      <section class="card chat-card" aria-label="DeepSeek 对话测试">
        <div class="section-title"><h2>DeepSeek 对话测试</h2><span id="chat-state" class="badge">待命</span></div>
        <div id="chat-log" class="chat-log" aria-live="polite"></div>
        <form id="chat-form" class="composer">
          <label class="muted" for="question">发送文字，检查流式对话是否正常</label>
          <textarea id="question" maxlength="4000" placeholder="例如：请用两句话介绍今天的天气需要哪些信息？" required></textarea>
          <div class="actions"><span id="notice" class="muted"></span><button id="send" type="submit">发送</button></div>
        </form>
      </section>
      <section class="card" aria-label="运行状态">
        <h2>运行状态</h2>
        <div id="status-grid" class="status-grid"><span class="muted">正在读取…</span></div>
      </section>
      <section class="card" aria-label="最近对话">
        <div class="section-title"><h2>最近对话</h2><span class="muted">最多 20 条</span></div>
        <div id="recent-list" class="recent-list"><span class="muted">正在读取…</span></div>
      </section>
    </main>
  </div>
  <script nonce="__CSP_NONCE__">
    const statusGrid = document.getElementById('status-grid');
    const recentList = document.getElementById('recent-list');
    const chatLog = document.getElementById('chat-log');
    const question = document.getElementById('question');
    const send = document.getElementById('send');
    const notice = document.getElementById('notice');
    const chatState = document.getElementById('chat-state');
    let csrfToken = '';

    function badge(ok, yes = '已配置', no = '待配置') {
      const el = document.createElement('span');
      el.className = 'badge ' + (ok ? 'ok' : 'warn');
      el.textContent = ok ? yes : no;
      return el;
    }
    function statusRow(label, value) {
      const name = document.createElement('span');
      name.textContent = label;
      statusGrid.append(name, value);
    }
    async function loadStatus() {
      const response = await fetch('/api/status', {cache: 'no-store'});
      if (!response.ok) throw new Error('无法读取后台状态');
      const value = await response.json();
      csrfToken = value.csrf_token;
      statusGrid.replaceChildren();
      statusRow('后台服务', badge(true, '运行中'));
      statusRow('音箱进程', badge(value.speaker === 'running', value.speaker === 'running' ? '运行中' : '状态未知', value.speaker === 'stale' ? '心跳已过期' : '状态未知'));
      statusRow('设备型号', Object.assign(document.createElement('span'), {textContent: value.hardware}));
      statusRow('对话模型', Object.assign(document.createElement('span'), {textContent: value.model}));
      statusRow('DeepSeek Key', badge(value.configured.deepseek_key));
      statusRow('MiniMax Key', badge(value.configured.minimax_key));
      statusRow('MiniMax Group ID', badge(value.configured.minimax_group));
      statusRow('小米登录凭据', badge(value.configured.xiaomi_auth));
      statusRow('音箱 DID', badge(value.configured.xiaomi_did));
    }
    async function loadRecent() {
      const response = await fetch('/api/recent', {cache: 'no-store'});
      if (!response.ok) throw new Error('无法读取最近对话');
      const value = await response.json();
      recentList.replaceChildren();
      if (!value.items.length) {
        const empty = document.createElement('span');
        empty.className = 'muted'; empty.textContent = '还没有对话记录';
        recentList.append(empty);
        return;
      }
      for (const item of value.items) {
        const block = document.createElement('div'); block.className = 'recent-item';
        const meta = document.createElement('div'); meta.className = 'recent-meta';
        meta.textContent = (item.source === 'speaker' ? '音箱' : '网页') + ' · ' + item.timestamp;
        const q = document.createElement('div'); q.className = 'recent-q'; q.textContent = '问：' + item.question;
        const a = document.createElement('div'); a.className = 'recent-a'; a.textContent = '答：' + item.answer;
        block.append(meta, q, a); recentList.append(block);
      }
    }
    function bubble(role, value) {
      const el = document.createElement('div');
      el.className = 'bubble ' + role;
      el.textContent = value;
      chatLog.append(el);
      chatLog.scrollTop = chatLog.scrollHeight;
      return el;
    }
    function consumeSse(frame, answer) {
      const lines = frame.split('\n');
      let kind = '', data = '';
      for (const line of lines) {
        if (line.startsWith('event:')) kind = line.slice(6).trim();
        if (line.startsWith('data:')) data += line.slice(5).trimStart();
      }
      if (!data) return;
      const payload = JSON.parse(data);
      if (kind === 'delta') answer.textContent += payload.text || '';
      if (kind === 'error') notice.textContent = payload.message || '对话失败';
      if (kind === 'done') loadRecent().catch(() => {});
      chatLog.scrollTop = chatLog.scrollHeight;
    }
    async function submit(event) {
      event.preventDefault();
      const text = question.value.trim();
      if (!text || !csrfToken) return;
      question.value = ''; send.disabled = true; notice.textContent = '';
      chatState.textContent = '回复中'; chatState.className = 'badge warn';
      bubble('user', text);
      const answer = bubble('assistant', '');
      try {
        const response = await fetch('/api/chat', {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken},
          body: JSON.stringify({question: text}),
        });
        if (!response.ok) throw new Error(response.status === 503 ? '请先配置 DeepSeek Key' : '请求失败：HTTP ' + response.status);
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let pending = '';
        while (true) {
          const {value, done} = await reader.read();
          if (done) break;
          pending += decoder.decode(value, {stream: true}).replace(/\r\n/g, '\n');
          let split;
          while ((split = pending.indexOf('\n\n')) !== -1) {
            consumeSse(pending.slice(0, split), answer);
            pending = pending.slice(split + 2);
          }
        }
        if (!answer.textContent && !notice.textContent) notice.textContent = '未收到回复';
      } catch (error) { notice.textContent = error.message || '请求失败'; }
      finally { send.disabled = false; chatState.textContent = '待命'; chatState.className = 'badge'; question.focus(); }
    }
    document.getElementById('chat-form').addEventListener('submit', submit);
    question.addEventListener('keydown', event => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) document.getElementById('chat-form').requestSubmit();
    });
    Promise.all([loadStatus(), loadRecent()]).catch(error => {notice.textContent = error.message || '后台连接失败';});
    setInterval(() => loadStatus().catch(() => {}), 30000);
  </script>
</body>
</html>"""
