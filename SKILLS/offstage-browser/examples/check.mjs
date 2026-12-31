import assert from 'node:assert/strict'
import { realpathSync } from 'node:fs'
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { requirePrivateDesktop, guardedContext, verifySimulation } from '../scripts/guarded-context.mjs'

export async function check(browser) {
  const context = await guardedContext(browser, { viewport: { width: 1650, height: 962 } })
  try {
    const page = await context.newPage()
    await page.goto(new URL('./practice.html', import.meta.url).href)
    const button = page.getByRole('button', { name: 'Start' })
    await verifySimulation(page)
    await button.click()
    await page.getByText('Playing', { exact: true }).waitFor({ timeout: 3000 })
    assert.equal(await page.evaluate(() => document.pointerLockElement?.id), 'game')
    await page.evaluate(() => document.exitPointerLock())
    await page.getByText('Paused', { exact: true }).waitFor({ timeout: 3000 })
    console.log('Start and pause passed with simulated pointer lock.')
  } finally {
    await context.close()
  }
}

if (process.argv[1] && pathToFileURL(realpathSync(process.argv[1])).href === import.meta.url) {
  requirePrivateDesktop()
  const project = createRequire(resolve('package.json'))
  let driver
  try {
    driver = project.resolve('playwright')
  } catch (cause) {
    throw new Error('Run from a project with Playwright installed and its matching Headless Shell.', { cause })
  }
  const { chromium } = project(driver)
  const browser = await chromium.launch({ headless: true, args: ['--enable-gpu', '--mute-audio'] })
  try {
    await check(browser)
  } finally {
    await browser.close()
  }
}
