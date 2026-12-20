/* SPDX-License-Identifier: Apache-2.0
 * workgraph one-click fill (ADR-0107). Runs from a bookmark on an
 * application page: reads the real form, asks the workgraph window served
 * by the board for answers, fills them, outlines each field (green = filled,
 * orange = left empty, with the reason) and NEVER clicks Submit. The page
 * and the workgraph window talk with postMessage only: the page's own
 * scripts never see the board token, and the page's Content-Security-Policy
 * does not apply to the window.
 */
(function () {
  'use strict';
  var BOARD = '__WG_BOARD__';
  var NAME = 'workgraph-fill';
  var GREEN = '#1a7f37', ORANGE = '#d97706';
  var TEST = location.protocol === 'file:' ? window.__WG_TEST__ : null;
  var CONFIRM = /thank(s| you)[^.]{0,60}(appl|submi|interest)|application (has been |was )?(submitted|received|sent)|we('ve| have) received your application|successfully (submitted|applied)/i;
  var ATS_FRAME = /(greenhouse\.io|lever\.co|ashbyhq\.com)\//i;
  var SKIP_LABEL = /autofill|apply with linkedin|^search$/i;

  function norm(s) { return String(s || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim(); }
  function visible(el) {
    if (!el || !el.getClientRects) return false;
    if (!el.getClientRects().length) return false;
    var cs = getComputedStyle(el);
    return cs.visibility !== 'hidden' && cs.display !== 'none';
  }
  function ownText(el, skip) {
    // the element's text without buttons, inputs, listboxes and `skip` nodes
    var out = [], walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = walker.nextNode())) {
      var p = n.parentElement, bad = false;
      while (p && p !== el.parentElement) {
        if (/^(BUTTON|SELECT|TEXTAREA|OPTION|SCRIPT|STYLE)$/.test(p.tagName) ||
            p.getAttribute('role') === 'listbox' || p.getAttribute('aria-live') ||
            (skip && skip.indexOf(p) >= 0)) { bad = true; break; }
        p = p.parentElement;
      }
      if (!bad && norm(n.nodeValue)) out.push(norm(n.nodeValue));
    }
    return norm(out.join(' '));
  }
  function firstText(container, skip) {
    // the question: the first block of text in the container
    var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null), n;
    while ((n = walker.nextNode())) {
      if (!norm(n.nodeValue)) continue;
      var p = n.parentElement, bad = false, q = p;
      while (q && q !== container.parentElement) {
        if (/^(BUTTON|SELECT|TEXTAREA|OPTION|SCRIPT|STYLE)$/.test(q.tagName) ||
            q.getAttribute('role') === 'listbox' || q.getAttribute('aria-live') ||
            (skip && skip.indexOf(q) >= 0)) { bad = true; break; }
        q = q.parentElement;
      }
      if (bad) continue;
      var block = p.closest('label,legend,h1,h2,h3,h4,h5,p,div,span') || p;
      if (!container.contains(block)) block = p;
      return ownText(block, skip);
    }
    return '';
  }
  var GENERIC = /^(attach|upload( file)?|enter manually|browse|choose file|select\.{0,3})$/i;
  function labelFor(el) {
    var t = '', ids = el.getAttribute('aria-labelledby');
    if (ids) {
      t = norm(ids.split(/\s+/).map(function (id) {
        var x = document.getElementById(id); return x ? ownText(x) : '';
      }).join(' '));
      if (t && !GENERIC.test(t)) return t;
    }
    var group = el.closest('[role=group][aria-labelledby]');
    if (group) {
      var g = document.getElementById(group.getAttribute('aria-labelledby'));
      if (g && ownText(g)) return ownText(g);
    }
    if (el.id) {
      var lab = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lab && ownText(lab) && !GENERIC.test(ownText(lab))) return ownText(lab);
    }
    var wrap = el.closest('label');
    if (wrap) {
      t = firstText(wrap, [el]);
      if (t && !GENERIC.test(t)) return t;
    }
    if (el.getAttribute('aria-label')) return norm(el.getAttribute('aria-label'));
    var up = el.parentElement;
    for (var k = 0; up && k < 4; k++, up = up.parentElement) {
      if (up.querySelectorAll('input:not([type=hidden]),select,textarea').length > 1) break;  // another field's text
      t = firstText(up, [el]);
      if (t && !GENERIC.test(t)) return t;
    }
    return norm(el.getAttribute('placeholder') || el.name || '');
  }
  function optionLabel(input) {
    if (input.id) {
      var lab = document.querySelector('label[for="' + CSS.escape(input.id) + '"]');
      if (lab && ownText(lab)) return ownText(lab);
    }
    var wrap = input.closest('label');
    if (wrap && ownText(wrap)) return ownText(wrap);
    return norm(input.value);
  }
  function groupLabel(inputs) {
    // the question above a set of radios or checkboxes
    var labels = inputs.map(function (i) {
      return (i.id && document.querySelector('label[for="' + CSS.escape(i.id) + '"]')) || i.closest('label');
    }).filter(Boolean);
    var skip = labels.concat(inputs);
    var fs = inputs[0].closest('fieldset');
    if (fs) {
      var lg = fs.querySelector('legend');
      if (lg && ownText(lg)) return { text: ownText(lg), box: fs };
    }
    var box = inputs[0].parentElement;
    while (box && !inputs.every(function (i) { return box.contains(i); })) box = box.parentElement;
    for (var k = 0; box && k < 6; k++, box = box.parentElement) {
      var t = firstText(box, skip);
      if (t) return { text: t, box: box };
    }
    return { text: inputs[0].name || '', box: inputs[0].parentElement };
  }
  function yesNoButtons(el) {
    var box = el.parentElement;
    for (var k = 0; box && k < 2; k++, box = box.parentElement) {
      var bs = Array.prototype.slice.call(box.querySelectorAll('button'));
      var yes = bs.find(function (b) { return /^yes$/i.test(norm(b.textContent)); });
      var no = bs.find(function (b) { return /^no$/i.test(norm(b.textContent)); });
      if (yes && no) {
        var entry = box.parentElement;
        var req = !!(entry && entry.querySelector('label') && /[*✱]/.test(entry.querySelector('label').textContent));
        return { yes: yes, no: no, required: req };
      }
    }
    return null;
  }
  function isRequired(el, label) {
    return !!(el.required || el.getAttribute('aria-required') === 'true' || /[*✱]\s*$/.test(label));
  }
  function boxOf(el) {
    var b = el;
    for (var k = 0; b && k < 6; k++, b = b.parentElement) {
      if (visible(b) && b.getBoundingClientRect().width > 24) return b;
    }
    return el.parentElement || el;
  }

  function press(el, key) {
    ['keydown', 'keyup'].forEach(function (t) {
      el.dispatchEvent(new KeyboardEvent(t, { key: key, code: key, bubbles: true, cancelable: true }));
    });
  }
  function clickOn(el) {
    // press and release: some wrappers open their list on mouseup, not mousedown
    ['mousedown', 'mouseup', 'click'].forEach(function (t) {
      el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, button: 0, view: window }));
    });
  }
  function control(input) {
    return input.closest('[class*=control]') || input.parentElement;
  }
  function listOptions(input) {
    // a combobox (React Select, Ashby) shows its options only when open
    return new Promise(function (resolve) {
      try {
        input.focus();
        clickOn(control(input));
        if (!comboOptions(input).length) press(input, 'ArrowDown');
      } catch (e) { resolve([]); return; }
      setTimeout(function () {
        var opts = comboOptions(input).map(function (o) { return norm(o.textContent); }).filter(Boolean);
        try { press(input, 'Escape'); input.blur(); } catch (e) { /* the list stays open; harmless */ }
        resolve(opts.slice(0, 300));
      }, 300);
    });
  }
  function comboOptions(input) {
    var id = input.getAttribute('aria-controls') || input.getAttribute('aria-owns');
    var root = id && document.getElementById(id);
    var all = Array.prototype.slice.call((root || document).querySelectorAll('[role=option]'));
    if (!root && input.id) {
      var mine = all.filter(function (o) { return o.id && o.id.indexOf('react-select-' + input.id + '-option') === 0; });
      if (mine.length) return mine;
    }
    return all.filter(visible);
  }

  function collect() {
    // every field the developer would fill, in page order
    var fields = [], controls = [], seen = new Set();
    var els = document.querySelectorAll('input,textarea,select');
    for (var k = 0; k < els.length; k++) {
      var el = els[k];
      if (seen.has(el)) continue;
      var type = (el.getAttribute('type') || '').toLowerCase();
      if (el.tagName === 'INPUT' && /^(hidden|submit|button|reset|image|search|password)$/.test(type)) continue;
      if (el.disabled || el.getAttribute('aria-hidden') === 'true') continue;
      if (el.closest('[role=dialog],[aria-modal=true]') && !el.closest('form')) continue;
      if (el.closest('#wg-fill-panel')) continue;
      var kind, f;
      if (type === 'radio' || type === 'checkbox') {
        var group = el.name ? Array.prototype.slice.call(document.querySelectorAll(
          'input[type=' + type + '][name="' + CSS.escape(el.name) + '"]')) : [el];
        var fsBoxes = type === 'checkbox' && group.length === 1 && el.closest('fieldset') ?
          Array.prototype.slice.call(el.closest('fieldset').querySelectorAll('input[type=checkbox]')) : [];
        if (fsBoxes.length > 1) group = fsBoxes;  // one question, a box per answer
        group.forEach(function (g) { seen.add(g); });
        var yn = type === 'checkbox' && group.length === 1 ? yesNoButtons(el) : null;
        if (yn) {  // Yes/No buttons over a hidden box (Ashby)
          var l0 = labelFor(el);
          f = { type: 'yesno', label: l0, options: ['Yes', 'No'], required: isRequired(el, l0) || yn.required };
          controls.push({ kind: 'yesno', el: el, yes: yn.yes, no: yn.no, box: boxOf(yn.yes.parentElement) });
        } else if (!group.some(function (g) { return visible(g) || visible(g.closest('label') || g.parentElement); })) {
          continue;
        } else if (type === 'checkbox' && group.length === 1) {
          var l1 = labelFor(el);
          f = { type: 'checkbox', label: l1, options: [], required: isRequired(el, l1) };
          controls.push({ kind: 'checkbox', el: el, box: boxOf(el.closest('label') || el) });
        } else {
          var q = groupLabel(group);
          f = { type: type === 'radio' ? 'radio' : 'checkboxes', label: q.text,
                options: group.map(optionLabel),
                required: group.some(function (g) { return isRequired(g, q.text); }) };
          controls.push({ kind: f.type, els: group, box: boxOf(q.box) });
        }
      } else {
        seen.add(el);
        if (type === 'file') kind = 'file';
        else if (el.tagName === 'SELECT') kind = 'select';
        else if (el.tagName === 'TEXTAREA') kind = 'textarea';
        else if (el.getAttribute('role') === 'combobox') kind = 'combobox';
        else kind = 'text';
        if (kind !== 'file' && !visible(el)) continue;
        var label = labelFor(el);
        f = { type: kind, label: label, required: isRequired(el, label), options: [] };
        if (kind === 'select') {
          f.options = Array.prototype.slice.call(el.options)
            .filter(function (o) { return o.value !== '' && !o.disabled; })
            .map(function (o) { return norm(o.textContent); });
        }
        controls.push({ kind: kind, el: el, box: boxOf(kind === 'file' ? (el.closest('label,[role=group],li') || el.parentElement) : el) });
      }
      if (!f.label || SKIP_LABEL.test(f.label)) { controls.pop(); continue; }
      f.i = fields.length;
      fields.push(f);
      if (fields.length >= 200) break;
    }
    return { fields: fields, controls: controls };
  }
  async function withComboOptions(found) {
    for (var k = 0; k < found.controls.length; k++) {
      if (found.controls[k].kind === 'combobox') {
        found.fields[k].options = await listOptions(found.controls[k].el);
      }
    }
    return found;
  }

  // ------------------------------------------------------------------ fill
  function setNative(el, value) {
    var proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype
      : el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    var desc = Object.getOwnPropertyDescriptor(proto, 'value');
    if (desc && desc.set) desc.set.call(el, value); else el.value = value;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }
  function sameText(a, b) { return norm(a).toLowerCase() === norm(b).toLowerCase(); }
  function pickIn(list, value, text) {
    var v = norm(value).toLowerCase();
    return list.find(function (x) { return sameText(text(x), value); }) ||
      list.find(function (x) { var t = norm(text(x)).toLowerCase(); return t && (t.indexOf(v) === 0 || v.indexOf(t) === 0); });
  }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function words(t) { return norm(t).toLowerCase().split(/[^a-z0-9]+/).filter(Boolean); }
  function bestOption(opts, value) {
    var hit = pickIn(opts, value, function (o) { return o.textContent; });
    if (hit) return hit;
    var want = words(value);
    return want.length ? opts.find(function (o) {
      var have = words(o.textContent);
      return want.every(function (w) { return have.indexOf(w) >= 0; });
    }) : null;
  }
  async function fillCombo(el, value) {
    el.focus();
    clickOn(control(el));
    await wait(200);
    var hit = bestOption(comboOptions(el), value);
    if (!hit) {  // type to search: the first part ("Faridabad" of "Faridabad, India")
      setNative(el, norm(value.split(',')[0]));
      press(el, 'Shift');
      for (var k = 0; k < 20 && !hit; k++) {
        await wait(200);
        var opts = comboOptions(el);
        hit = bestOption(opts, value) || (opts.length === 1 ? opts[0] : null);
      }
    }
    if (!hit) { press(el, 'Escape'); return 'typed "' + value + '"; pick the matching entry from the list'; }
    clickOn(hit);
    await wait(100);
    return '';
  }
  function fillOne(c, a, file) {
    var v = a.value;
    if (c.kind === 'text' || c.kind === 'textarea') { setNative(c.el, v); return ''; }
    if (c.kind === 'select') {
      var o = pickIn(Array.prototype.slice.call(c.el.options), v, function (x) { return x.textContent; });
      if (!o) return 'no option "' + v + '"';
      setNative(c.el, o.value); return '';
    }
    if (c.kind === 'radio') {
      var r = pickIn(c.els, v, optionLabel);
      if (!r) return 'no choice "' + v + '"';
      if (!r.checked) r.click();
      return '';
    }
    if (c.kind === 'checkboxes') {  // one or more answers, a line each
      var missed = [];
      v.split('\n').forEach(function (one) {
        var b = pickIn(c.els, one, optionLabel);
        if (!b) missed.push(one); else if (!b.checked) b.click();
      });
      return missed.length ? 'no choice "' + missed.join('", "') + '"' : '';
    }
    if (c.kind === 'yesno') {
      var btn = /^yes$/i.test(v) ? c.yes : /^no$/i.test(v) ? c.no : null;
      if (!btn) return 'no choice "' + v + '"';
      if (btn.getAttribute('aria-pressed') !== 'true') clickOn(btn);
      return '';
    }
    if (c.kind === 'checkbox') {  // "No" = leave it unticked
      if (c.el.checked !== (v !== 'No')) c.el.click();
      return '';
    }
    if (c.kind === 'file') {
      if (!file || !file.data) return file && file.error ? 'résumé: ' + file.error : 'no résumé file from workgraph';
      var dt = new DataTransfer();
      dt.items.add(new File([file.data], file.name, { type: file.type || 'application/pdf' }));
      c.el.files = dt.files;
      c.el.dispatchEvent(new Event('input', { bubbles: true }));
      c.el.dispatchEvent(new Event('change', { bubbles: true }));
      return '';
    }
    return 'cannot fill a ' + c.kind;
  }
  function mark(c, color, why) {
    var b = c.box;
    if (!b) return;
    b.style.outline = '3px solid ' + color;
    b.style.outlineOffset = '2px';
    b.setAttribute('data-wg-fill', color === GREEN ? 'filled' : 'empty');
    if (why) b.setAttribute('title', 'workgraph: ' + why);
  }
  async function fillAll(found, answers, file) {
    var report = { filled: 0, empty: [], resume: false, required_empty: 0 };
    var byI = {};
    answers.forEach(function (a) { byI[a.i] = a; });
    // the résumé first: some forms read it and fill fields, which we then overwrite
    var order = found.controls.map(function (_, k) { return k; });
    order.sort(function (x, y) { return (found.controls[y].kind === 'file') - (found.controls[x].kind === 'file'); });
    var fileWent = false;
    for (var n = 0; n < order.length; n++) {
      var k = order[n], c = found.controls[k], f = found.fields[k], a = byI[f.i] || { value: '', note: 'no answer' };
      if (fileWent && c.kind !== 'file') { await wait(TEST ? 0 : 1500); fileWent = false; }
      var why = a.value ? '' : (a.note || 'no answer');
      if (a.value) {
        try { why = c.kind === 'combobox' ? await fillCombo(c.el, a.value) : fillOne(c, a, file); }
        catch (e) { why = 'could not fill: ' + (e && e.message || e); }
        if (!why && c.kind === 'file') { report.resume = true; fileWent = true; }
      }
      if (why) {
        mark(c, ORANGE, why);
        report.empty.push({ label: f.label, why: why, required: f.required, k: k });
        if (f.required) report.required_empty++;
      } else {
        mark(c, GREEN, a.note || (a.kind ? 'from your ' + a.kind : ''));
        report.filled++;
      }
    }
    return report;
  }

  // ----------------------------------------------------------------- panel
  function panel() {
    var p = document.getElementById('wg-fill-panel');
    if (!p) {
      p = document.createElement('div');
      p.id = 'wg-fill-panel';
      p.setAttribute('style', 'position:fixed;right:16px;bottom:16px;z-index:2147483647;' +
        'max-width:360px;max-height:60vh;overflow:auto;background:#fff;color:#1f2328;' +
        'font:13px -apple-system,system-ui,sans-serif;border:2px solid #0969da;' +
        'border-radius:8px;padding:10px 12px;box-shadow:0 6px 24px rgba(0,0,0,.25);line-height:1.4;text-align:left');
      document.body.appendChild(p);
    }
    return p;
  }
  function el(tag, text, style) {
    var e = document.createElement(tag);
    if (text) e.textContent = text;
    if (style) e.setAttribute('style', style);
    return e;
  }
  function show(lines, buttons) {
    var p = panel();
    p.textContent = '';
    var head = el('div', 'workgraph fill', 'font-weight:600;margin-bottom:4px');
    var x = el('button', '×', 'float:right;border:0;background:none;font-size:16px;cursor:pointer');
    x.onclick = function () { p.remove(); };
    head.appendChild(x);
    p.appendChild(head);
    lines.forEach(function (l) { p.appendChild(typeof l === 'string' ? el('div', l, 'margin:3px 0') : l); });
    (buttons || []).forEach(function (b) {
      var btn = el('button', b[0], 'margin:6px 6px 0 0;padding:4px 10px;cursor:pointer');
      btn.onclick = b[1];
      p.appendChild(btn);
    });
  }
  function summary(lead, rep, found) {
    var lines = [];
    if (lead) lines.push(el('div', lead.company + ' — ' + lead.title, 'font-weight:600'));
    lines.push(rep.filled + ' filled (green), ' + rep.empty.length + ' left for you (orange)' +
      (rep.required_empty ? ', ' + rep.required_empty + ' of them required' : '') + '.');
    lines.push(rep.resume ? 'Résumé attached.' : 'Résumé not attached.');
    var ul = el('ul', '', 'margin:4px 0;padding-left:18px');
    rep.empty.forEach(function (e) {
      var li = el('li', (e.required ? '* ' : '') + e.label + ': ' + e.why, 'cursor:pointer;color:#b45309');
      li.onclick = function () { found.controls[e.k].box.scrollIntoView({ block: 'center' }); };
      ul.appendChild(li);
    });
    if (rep.empty.length) lines.push(ul);
    lines.push(el('div', 'Check every field, then submit it yourself. workgraph never submits.', 'color:#57606a'));
    return lines;
  }

  // --------------------------------------------------------------- the bridge
  var bridge = null, waiting = {};
  function onMessage(e) {
    if (e.origin !== BOARD || (bridge && e.source !== bridge)) return;
    var d = e.data || {};
    if (d.wg === 'ready' && waiting.ready) { var r = waiting.ready; waiting.ready = null; r(); }
    else if (waiting[d.wg]) { var f = waiting[d.wg]; waiting[d.wg] = null; f(d); }
    else if (d.wg === 'status') show([d.text]);
  }
  function until(kind, ms) {
    return new Promise(function (res, rej) {
      waiting[kind] = res;
      setTimeout(function () { if (waiting[kind] === res) { waiting[kind] = null; rej(new Error('timeout')); } }, ms);
    });
  }
  async function openBridge() {
    if (TEST) return;
    window.removeEventListener('message', onMessage);
    window.addEventListener('message', onMessage);
    var w = window.open('', NAME, 'popup,width=400,height=520,left=' + (screen.availWidth - 420) + ',top=40');
    if (!w) throw new Error('the browser blocked the workgraph window: allow pop-ups for this site and run the bookmark again');
    bridge = w;
    var fresh = false;
    try { fresh = w.location.href === 'about:blank'; } catch (e) { fresh = false; }
    var ready = until('ready', 15000);
    if (fresh) w.location.href = BOARD + '/fill/bridge';
    else w.postMessage({ wg: 'hello' }, BOARD);
    await ready;
  }
  async function ask(msg, reply, ms) {
    if (TEST) return TEST.reply(msg);
    var got = until(reply, ms || 120000);
    bridge.postMessage(msg, BOARD);
    return got;
  }

  // ------------------------------------------------------------------- run
  function done() { return CONFIRM.test(document.body ? document.body.innerText.slice(0, 20000) : ''); }
  function frameForm() {
    var fs = document.querySelectorAll('iframe[src]');
    for (var k = 0; k < fs.length; k++) if (ATS_FRAME.test(fs[k].src)) return fs[k].src;
    return '';
  }
  function offerApplied(lead) {
    show([lead ? lead.company + ' — ' + lead.title : '', 'Submitted? Mark it as applied (the board\'s I applied).'],
      [['Mark as applied', async function () {
        try {
          var r = await ask({ wg: 'applied' }, 'marked', 30000);
          show([r.ok ? 'Marked as applied. Undo is on the board.' : 'Not marked: ' + r.error]);
        } catch (e) { show(['Not marked: ' + e.message]); }
      }]]);
  }
  function watchSubmit(lead, found) {
    var start = location.href, form = found.controls.length ? found.controls[0].el || found.controls[0].els[0] : null;
    var before = done();  // a job text may already say "thank you for your interest"
    var t = setInterval(function () {
      var gone = form && !document.contains(form), now = done();
      if ((now && (!before || gone)) || (location.href !== start && gone)) { clearInterval(t); offerApplied(lead); }
    }, 1000);
    setTimeout(function () { clearInterval(t); }, 3 * 3600 * 1000);
  }
  async function run() {
    var found = collect();
    if (!found.fields.length) {
      if (done()) {
        await openBridge();
        var d = await ask({ wg: 'fill', url: location.href, fields: [], done: true }, 'done');
        offerApplied(d.lead);
        return;
      }
      var src = frameForm();
      if (src) {
        show(['The form is inside a frame from another site, where a bookmark cannot reach.'],
          [['Open the form itself', function () { location.href = src; }]]);
        return;
      }
      show(['No form fields found on this page. Open the application form and run the bookmark again.']);
      return;
    }
    show(['Reading the form…']);
    await openBridge();
    await withComboOptions(found);
    show(['Asking workgraph for your answers…']);
    var payload = found.fields.map(function (f) {
      return { i: f.i, label: f.label, type: f.type, options: f.options, required: f.required };
    });
    var out = await ask({ wg: 'fill', url: location.href, fields: payload }, 'answers', 600000);
    var rep = await fillAll(found, out.answers || [], out.resume);
    show(summary(out.lead, rep, found));
    if (TEST) { TEST.done(found, rep); return; }
    watchSubmit(out.lead, found);
  }
  if (TEST && TEST.collectOnly) { withComboOptions(collect()).then(function (f) { TEST.collected(f); }); return; }
  run().catch(function (e) { show(['workgraph fill stopped: ' + (e && e.message || e)]); if (TEST) TEST.failed(e); });
})();
void 0;
