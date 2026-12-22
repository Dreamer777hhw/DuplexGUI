// Native desktop input needs Chromium's real selected tab. Playwright normally
// forces every page visible/focused via its own CDP session. Change only that
// emulation request, without altering installed library files or browser input.
'use strict';
const connection = process.env.DUPLEXBENCH_NATIVE_FOCUS_CONNECTION;
if (!connection) throw new Error('Native desktop focus hook requires its pinned driver module');
const { CRSession } = require(connection);
if (!CRSession || typeof CRSession.prototype.send !== 'function') {
  throw new Error('Unsupported Playwright Chromium driver for native focus');
}
const originalSend = CRSession.prototype.send;
CRSession.prototype.send = function(method, params) {
  if (method === 'Emulation.setFocusEmulationEnabled' && params && params.enabled) {
    return originalSend.call(this, method, { ...params, enabled: false });
  }
  return originalSend.apply(this, arguments);
};
