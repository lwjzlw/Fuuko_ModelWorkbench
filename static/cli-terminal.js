'use strict';
(async function () {
  if (parent === window) return;
  const host = parent.nativeTerminalHost(window);
  if (!host) return;
  try {
    const term = new Terminal({
      cols: 90, rows: 28, scrollback: 3000, fontSize: 14,
      fontFamily: 'Cascadia Mono, Consolas, monospace',
      theme: {background: '#15171a'}, allowProposedApi: false,
      linkHandler: {activate() {}, allowNonHttpProtocols: false}
    });
    // Native output may contain OSC clipboard requests. The browser clipboard belongs to the user.
    term.parser.registerOscHandler(52, () => true);
    const fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(document.getElementById('terminal'));
    fit.fit();
    const session = await host.start(term.cols, term.rows);
    if (!session) return;
    if (session.web_url) {
      const address = new URL(session.web_url);
      if (address.protocol !== 'http:' || address.hostname !== '127.0.0.1' || !address.port ||
          address.username || address.password) throw new Error('原生界面没有返回有效的回环地址。');
      term.dispose();
      const frame = document.createElement('iframe');
      frame.title = 'DSH 原生工作界面';
      frame.referrerPolicy = 'no-referrer';
      frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms allow-downloads');
      frame.style.cssText = 'display:block;border:0;width:100%;height:100%';
      frame.src = address.href;
      document.body.replaceChildren(frame);
      while (host.active()) {
        const state = await host.call({action:'poll', after:0});
        if (state.done) {
          host.status(state.error || 'DSH 已退出');
          break;
        }
        await new Promise(resolve => setTimeout(resolve, 2000));
      }
      await host.finish();
      return;
    }
    term.focus();
    let writing = Promise.resolve();
    function queue(event) {
      writing = writing.then(() => host.call(event)).catch(error => host.status(error.message));
    }
    term.onData(text => {
      for (let offset = 0; offset < text.length;) {
        let end = Math.min(offset + 16384, text.length);
        if (end < text.length && text.charCodeAt(end) >= 0xDC00 && text.charCodeAt(end) <= 0xDFFF) end--;
        queue({action: 'input', text: text.slice(offset, end)});
        offset = end;
      }
    });
    term.onResize(({cols, rows}) => queue({action: 'resize', cols, rows}));
    const observer = new ResizeObserver(() => fit.fit());
    observer.observe(document.body);
    try {
      let after = 0;
      while (host.active()) {
        const event = await host.call({action: 'poll', after});
        if (!host.active()) break;
        if (event.truncated) term.reset();
        if (event.text) await new Promise(resolve => term.write(event.text, resolve));
        after = event.next;
        if (event.done) {
          host.status(event.error || ('终端已退出' + (event.exit == null ? '' : ' · 退出码 ' + event.exit)));
          break;
        }
      }
    } finally {
      observer.disconnect();
      await host.finish();
    }
  } catch (error) {
    host.status(error.message);
    await host.finish();
  }
})();
