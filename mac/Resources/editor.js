(() => {
  const bytes = Uint8Array.from(atob("__DOPPIO_PAYLOAD__"), c => c.charCodeAt(0))
  const action = JSON.parse(new TextDecoder().decode(bytes))
  const fail = reason => { throw new Error("ERROR " + reason) }
  const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== "hidden"
  const one = (root, query) => {
    const items = [...root.querySelectorAll(query)].filter(visible)
    if (items.length !== 1) fail("Expected one visible " + query)
    return items[0]
  }
  try {
    if (!document.hasFocus() || document.visibilityState !== "visible") fail("Tab inactive")
    if (location.origin !== "https://mail.google.com") fail("Use Gmail")
    const subject = one(document, 'input[name="subjectbox"]')
    const root = subject.closest('[role="dialog"]') || subject.closest("form")
    if (!root) fail("Use a single pop-out draft")
    const body = one(root, '[role="textbox"][contenteditable="true"]')
    const address = /[\w.+-]+@[\w.-]+\.[a-z]+/i
    const account = one(document, 'a[aria-label*="Google Account"]')
    const sender = account.getAttribute("aria-label").match(address)?.[0]
    const draft = root.querySelector('input[name="draft"]')?.value
    if (!sender || !draft || draft === "undefined") fail("Wait for autosave and verify the account")
    const chips = [...root.querySelectorAll('[data-hovercard-id],[email]')].filter(e => !body.contains(e) && visible(e))
    const recipients = [...new Set(chips.map(el => el.getAttribute("email") || el.dataset.hovercardId).filter(a => address.test(a)))]
    if (!recipients.length) fail("No resolved recipients")
    if (root.querySelector('input[name="from"],[download_url],[aria-label*="Remove attachment"],[data-attachment-id],.aQH,.dL') ||
        [...root.querySelectorAll('[name="cc"],[name="bcc"]')].some(el => el.value || visible(el)) ||
        body.querySelector("img,iframe,object")) fail("Only simple drafts without aliases, Cc, Bcc or attachments")
    const read = () => JSON.stringify({sender, recipients, draft, subject:subject.value,
      body:body.innerText, html:body.innerHTML, accountPath:location.pathname})
    if (action.op === "preview") return read()
    if (read() !== action.expected) fail("Draft changed, review again")
    if (action.op === "send") {
      const send = one(root,'[role="button"][data-tooltip^="Send ("]')
      if (send.getAttribute("aria-disabled") === "true") fail("Send disabled")
      send.click()
      return "Send requested, delivery unknown. Inspect Sent."
    }
    if (action.op !== "compose") fail("Unknown operation")
    // Newlines in ordinary text nodes collapse in HTML and in the delivered message.
    // Model content always goes through createTextNode, including underlined spans.
    const appendLines = (parent, text) => {
      text.split(/\r\n?|\n/).forEach((line, i) => {
        if (i) parent.append(document.createElement("br"))
        if (line) parent.append(document.createTextNode(line))
      })
    }
    const plain = node => node.nodeName === "BR" ? "\n" :
      node.nodeType === Node.TEXT_NODE ? node.data : [...node.childNodes].map(plain).join("")
    const nodes = action.paragraphs.map(p => {
      const div = document.createElement("div")
      div.style.fontFamily = p.font
      div.style.fontSize = p.size + "px"
      const parts = action.underline ? p.text.split(action.underline) : [p.text]
      parts.forEach((text,i) => {
        if (i) {
          const u = document.createElement("u")
          appendLines(u, action.underline)
          div.append(u)
        }
        appendLines(div, text)
      })
      if (!p.text) div.append(document.createElement("br"))
      return div
    })
    subject.value = action.subject
    subject.dispatchEvent(new Event("input",{bubbles:true}))
    body.replaceChildren(...nodes)
    body.dispatchEvent(new InputEvent("input",{bubbles:true,inputType:"insertText"}))
    if (body.children.length !== nodes.length || subject.value !== action.subject ||
        nodes.some((node,i) => body.children[i] !== node ||
              plain(node) !== (action.paragraphs[i].text.replace(/\r\n?/g,"\n") || "\n") ||
              parseFloat(getComputedStyle(node).fontSize) !== action.paragraphs[i].size)) fail("Readback mismatch")
    return JSON.stringify({paragraphs:nodes.length, underlined:body.querySelectorAll("u").length,
      subject:"plain", fonts:nodes.map(n=>getComputedStyle(n).fontFamily)})
  } catch (err) { return err.message.startsWith("ERROR") ? err.message : "ERROR Editor rejected operation" }
})()
