import { expect, test } from 'vite-plus/test'
import { page, userEvent } from 'vitest/browser'

test('native typing, shortcuts, focus and click', async ({ onTestFinished }) => {
  document.body.innerHTML = '<label>Code<textarea></textarea></label><button>Run</button><output></output>'
  const events = []
  const input = document.querySelector('textarea')
  const button = document.querySelector('button')
  const controller = new AbortController()
  onTestFinished(() => controller.abort())
  for (const type of ['input', 'keydown', 'click', 'contextmenu']) {
    document.addEventListener(type, event => { if (type === 'contextmenu') event.preventDefault(); events.push(event) }, { signal: controller.signal })
  }
  button.onclick = () => { document.querySelector('output').textContent = input.value }
  const code = page.getByRole('textbox', { name: 'Code' })
  await code.fill('original')
  await userEvent.type(code, ' text\nnext')
  await expect.element(code).toHaveValue('original text\nnext')
  const mod = navigator.platform.includes('Mac') ? 'Meta' : 'Control'
  await userEvent.keyboard(`{${mod}>}`)
  await userEvent.keyboard(`a{/${mod}}`)
  await userEvent.type(code, '41 + 1')
  await userEvent.tab()
  await expect.element(page.getByRole('button', { name: 'Run' })).toHaveFocus()
  await userEvent.keyboard('{Enter}')
  const output = page.getByRole('status')
  await expect.element(output).toHaveTextContent('41 + 1')
  await userEvent.tab({ shift: true })
  await expect.element(code).toHaveFocus()
  await code.clear()
  await code.fill('one two three')
  button.style.cssText = 'display: none; margin-top: 100vh'
  window.addEventListener('scroll', () => {
    const replacement = button.cloneNode(true)
    replacement.onclick = button.onclick
    button.replaceWith(replacement)
  }, { once: true })
  setTimeout(() => { button.style.display = 'block' }, 300)
  await page.getByRole('button', { name: 'Run', includeHidden: true }).click()
  await expect.element(output).toHaveTextContent('one two three')
  const selected = () => getSelection().toString().trim()
  await output.dblClick()
  expect(selected()).toBe('two')
  await output.tripleClick()
  expect(selected()).toBe('one two three')
  await output.click({ button: 'right' })
  expect(events.find(e => e.type === 'contextmenu')?.button).toBe(2)
  expect(events.length).toBeGreaterThan(5)
  expect(events.every(e => e.isTrusted)).toBe(true)
})

test.skipIf(!import.meta.env.FASTCDP_TEST_FAILURE)('failure retains its rendered page', () => {
  document.body.innerHTML = '<h1>Inspect this failure</h1>'
  expect(document.querySelector('h1').textContent).toBe('Expected heading')
})
