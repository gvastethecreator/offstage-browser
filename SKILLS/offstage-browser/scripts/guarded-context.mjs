import { execFileSync } from 'node:child_process'
import { realpathSync } from 'node:fs'
import { basename } from 'node:path'
import { fileURLToPath } from 'node:url'

const launcher = fileURLToPath(new URL('./private-desktop.py', import.meta.url))

function verify(...args) {
  return execFileSync('python.exe', ['-I', '-B', launcher, '--verify-desktop', ...args], {
    encoding: 'utf8', windowsHide: true, timeout: 10000
  })
}

// Call before launching. Check the actual browser again when creating the context.
export function requirePrivateDesktop() {
  if (process.platform !== 'win32') return
  verify()
  const shell = process.env.PW_HEADLESS_SHELL
  if (!shell || basename(realpathSync(shell)).toLowerCase() !== 'chrome-headless-shell.exe') {
    throw Error('Set PW_HEADLESS_SHELL to the verified Playwright Headless Shell path before launch.')
  }
}

function installSimulation() {
  let target = null
  const change = () => document.dispatchEvent(new Event('pointerlockchange'))
  const override = (object, key, value) => Object.defineProperty(object, key, {
    value, writable: false, configurable: false
  })
  const refuse = () => Promise.reject(new DOMException('Fullscreen disabled for this test', 'NotAllowedError'))
  for (const key of ['requestFullscreen', 'webkitRequestFullscreen', 'webkitRequestFullScreen']) {
    if (key in Element.prototype) override(Element.prototype, key, refuse)
  }
  override(Element.prototype, 'requestPointerLock', function simulatedLock() {
    target = this
    queueMicrotask(change)
    return Promise.resolve()
  })
  override(Document.prototype, 'exitPointerLock', function simulatedExit() {
    if (target === null) return
    target = null
    queueMicrotask(change)
  })
  Object.defineProperty(Document.prototype, 'pointerLockElement', {
    get: () => target, configurable: false
  })
  override(window, '__simulatedPointerLock', Element.prototype.requestPointerLock)
}

export async function guardedContext(browser, options) {
  if (process.platform === 'win32') {
    requirePrivateDesktop()
    const session = await browser.newBrowserCDPSession()
    try {
      const { processInfo } = await session.send('SystemInfo.getProcessInfo')
      const pid = processInfo.find(entry => entry.type === 'browser')?.id
      if (!Number.isSafeInteger(pid)) throw Error('Missing browser PID. Stop before input.')
      const actual = JSON.parse(verify(String(pid)))
      if (realpathSync(actual).toLowerCase() !== realpathSync(process.env.PW_HEADLESS_SHELL).toLowerCase()) {
        throw Error('Unexpected browser executable. Stop before input.')
      }
    } finally {
      await session.detach()
    }
  }
  const context = await browser.newContext(options)
  try {
    await context.addInitScript(installSimulation)
    return context
  } catch (error) {
    await context.close()
    throw error
  }
}

// Check the current document in the target frame after navigation and before input.
export async function verifySimulation(frame) {
  const guarded = await frame.evaluate(() =>
    typeof window.__simulatedPointerLock === 'function' &&
    window.__simulatedPointerLock === Element.prototype.requestPointerLock)
  if (!guarded) throw Error('Missing pointer lock simulation. Stop before input.')
}
