// Permission probe only. This page never connects a recorder or sends audio.
(() => {
  'use strict';
  if (window.top !== window.self) return;
  const test = document.getElementById('test');
  const status = document.getElementById('status');
  const help = document.querySelector('details');
  document.querySelector('main').hidden = false;
  document.getElementById('close').onclick = () => window.close();
  const errors = {
    NotAllowedError: '麦克风访问未获允许。请检查 Chrome 和系统权限后重试。',
    SecurityError: '麦克风被浏览器策略限制。请检查 Chrome 的权限设置。',
    NotFoundError: '未找到麦克风。请连接设备并检查默认输入设备。',
    NotReadableError: '无法读取麦克风。请关闭可能独占设备的程序，检查系统设置后重试。',
    AbortError: '设备启动中断，请重新连接麦克风后重试。'
  };
  function show(state, message) {
    status.dataset.state = state;
    status.textContent = message;
    help.open = state === 'error';
  }
  test.onclick = async event => {
    if (!event.isTrusted || test.disabled || document.hidden) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      show('error','当前环境不支持麦克风访问。请从 Chrome 评审侧栏打开此页。');
      return;
    }
    test.disabled = true;
    show('waiting','正在请求权限，请按 Chrome 提示操作。');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio:true});
      const tracks = stream.getTracks();
      tracks.forEach(track => track.stop());
      if (!tracks.length) {
        show('error', errors.NotFoundError);
        return;
      }
      show('ready','麦克风已获授权并释放。请关闭本页，回到侧栏开启听写。');
      // The panel may already have closed. This signal carries no device data.
      try { await chrome.runtime.sendMessage({type:'spark-microphone-ready'}); } catch {}
    } catch (error) {
      show('error',errors[error.name] || '麦克风测试未完成。请检查设备和权限后重试。');
    } finally {
      test.disabled = false;
    }
  };
})();
