# ADR-0107: One-click form fill: a bookmark fills the employer's form and stops before Submit

- **Status:** Accepted
- **Date:** 2026-12-20
- **Related:** ADR-0084 (leads board), ADR-0085 (form fill answers), ADR-0106 (prepared apply
  queue), ADR-0090 (nothing that costs money), ADR-0092 (local models only)

## Context

With the apply queue (ADR-0106) every answer is ready on the board, but applying still means copying
each answer into the employer's form by hand and attaching the résumé through Finder. Of 246 direct
forms on 2026-12-20, 233 were Greenhouse (169), Ashby (53) or Lever (11). Only Greenhouse publishes
a job's exact fields (public API, `?questions=true`); for Lever and Ashby the board shows "usual
fields", which are a guess.

Two facts, measured on 2026-12-20, decide the design:

1. Greenhouse and Ashby application pages send a `Content-Security-Policy` whose `connect-src` and
   `script-src` do not allow `127.0.0.1`. A script on those pages cannot `fetch` the local board or
   load a script from it.
2. None of the three sends `Cross-Origin-Opener-Policy`, so a page can open a window and talk to it
   with `postMessage`.

## Decision

1. **workgraph never submits a form.** The fill script never clicks Submit, never calls `submit()`
   or `requestSubmit()`, and never looks for the submit button. The developer checks every field and
   submits. This rule from ADR-0085 is unchanged.
2. **A bookmark, not an extension.** The board page shows a link "Fill with workgraph" to drag to the
   bookmarks bar. Its address is `javascript:` plus the whole fill script (`career/leads/fill.js`),
   because the page's CSP would block loading the script from 127.0.0.1. The same script is served at
   `GET /fill.js` for reading. Bookmarks run in Chrome, Safari, Firefox and Edge on any Mac; nothing
   to install or sign.
3. **The page talks to a helper window, never to the board.** The script opens one small window,
   `GET /fill/bridge` on the board (named `workgraph-fill`, reused while it is open). Only that window
   holds the board token and calls the board. The page and the window exchange `postMessage` only, so
   the page's own scripts (analytics, ads) never see the token or other jobs, and the page's CSP does
   not apply. The window accepts messages only from the window that opened it, replies only to that
   page's origin, and cannot be framed (`X-Frame-Options: DENY`, `frame-ancestors 'none'`).
4. **The real form, read on the page.** The script reads every field the developer would fill:
   labels (`aria-labelledby`, `label[for]`, the wrapping label, the field group's heading, an
   `aria-label`, the placeholder), input types, select and radio options, combobox options (opened
   with a press and release, as React Select and Greenhouse's wrapper need), Yes/No button pairs
   (Ashby), checkbox groups in a fieldset, and required marks (`required`, `aria-required`, `*`,
   `✱`). So Lever and Ashby forms are exact too. Ashby's own "Autofill from resume" box is skipped.
5. **Answers from the prepared answers.** The window sends the labels to
   `POST /api/autofill/answers`, which answers through the same rules as the board's "What to fill
   in" (`formfill.suggest_answers`: profile, rules, saved drafts) with small page-shape helpers in
   `career/leads/autofill.py`: an option that holds the answer (a "$40-$49" range for a rate of 45, a
   phone country picker's "India +91"), a consent checkbox, a Yes/No question that only a stray word
   matched ("electricity" contains "city"), and a "which tools do you use" box group ticked from the
   skills on the résumé. `formfill` itself is unchanged, so the board's answers are the same as before.
6. **Fill, mark, never guess.** Text and textareas get the value through the native setter plus
   `input` and `change` events (React keeps it); selects, radios, checkboxes and Yes/No buttons get
   clicks; comboboxes get the typed text and a click on the matching option. The résumé is fetched by
   the window from `GET /api/autofill/resume?id=LEAD` and set on the file input through
   `DataTransfer`, first, because some forms read it and fill fields. Every filled field is outlined
   green; every field left empty is outlined orange with the reason in its tooltip and in a small
   panel (required ones marked).
7. **Which lead.** `POST /api/autofill/match` finds the lead by the page address in
   `apply-links.json`: the ATS job id (Greenhouse number, a page's `gh_jid`, the embed form's `token`,
   Lever or Ashby id), else the same page address. No match: the window lists the board's open leads
   to pick from.
8. **Mark as applied.** When a confirmation text appears, or the address changes and the form is
   gone, the panel offers "Mark as applied"; the window also has the button. It calls
   `POST /api/applied`, the board's own I applied endpoint, with the same body, so the pipeline row
   is the same and the board's Undo takes it back. Running the bookmark again on a confirmation page
   offers the same button.
9. **Security.**
   - The server binds 127.0.0.1 only; every request's `Host` must be the board's (DNS rebinding).
   - The autofill API needs the per-server token (`X-Board-Token`), also on the résumé download.
   - CORS answers only the autofill API and only for allowed origins: the Greenhouse, Lever and Ashby
     application hosts (EU hosts too) and the employer sites an apply link points to, never a job
     board. Preflights get `Access-Control-Allow-Private-Network: true` when Chrome asks (Private
     Network Access). Other origins get 403. The board's own buttons still accept only the board's
     origin.
   - The page origin the window reports must be allowed, or the developer allows it in the window
     ("Fill it" on an unknown site, item 10).
   - The window fills without asking only on the fixed ATS hosts. An employer site from an apply
     link is asked about once per window: apply links are scraped from job posts, and any page can
     open the window itself, so a hostile site named in a post must not receive answers or the
     résumé without the developer saying yes.
   - All autofill endpoints read only; the one write is the existing `POST /api/applied`.
   - The résumé endpoint takes a lead id, never a path. It serves only a file inside the tailored
     folder (resolved, so no `..` or link leads out) or a résumé named in the config, with a résumé
     file type.
   - Request logging stays off by default, and request lines carry no answers (answers travel in
     POST bodies and `postMessage`). No token or answer is written to a log.
10. **Unknown ATS or employer site.** The window asks "Fill the form on HOST anyway?". On yes, the
    script fills by label where it can and lists what it could not fill and why. A failure in one
    field never stops the others; any error ends in the panel's message, and the page is untouched
    beyond the fields filled.
11. **Setting `autofill`** (default off): `career leads config --autofill on`. Off: the board's HTML
    is the same as before and every new route answers 404. The board's Copy buttons and "What to fill
    in" stay as they are, as the fallback.

## Consequences

- Applying is: open the job, click the bookmark, check the orange fields, submit, Mark as applied.
- Live check (2026-12-20, real open jobs, nothing submitted): Greenhouse 14 fields filled, 1 left (an
  optional cover letter); Lever 12 filled, 8 left (yes/no and notice-period choices); Ashby 9 filled,
  3 left; the résumé attached on each.
- The bookmark changes only when `fill.js` changes enough to matter; the window and the answers are
  served by the board, so most fixes need no new bookmark. A board restart gives a new token; the
  window takes it from its own page and retries once.
- Rejected: a browser extension (install and review per browser, store terms); filling from the
  board's page through a remote-controlled browser (needs the developer's sessions in an automation
  browser); a cloud model (ADR-0092); clicking Submit (the developer's check is the point).
