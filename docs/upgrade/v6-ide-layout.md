# V6 IDE review: public synthetic exercise and personal import

This incremental UI preserves the Vue workbench, V5 evidence gates, prior
project revisions, and the advanced/classic entry points. Apple Design
Skill reference remains the pinned MIT project-local documentation recorded
in `v6-design-reference.md`. The workspace uses a compact scope strip, five
resource categories, a read-only code pane, four inspector tabs, pointer/
keyboard splitters, focus-on-code, and an actual status/log strip. Width,
theme and last scope are optional local browser preferences, scoped using a
SHA-256 identifier of the authenticated personal account. No password,
session token, CSRF value, source text, evidence body, or human note is
stored in browser preferences. The demo does not persist these preferences.
Demo reset restores the original demo guide and default layout.

Personal import starts from a metadata preview and explicit authorization.
Directory, ZIP and a supported single file are available. A dropped single
file is supported; directory drops are not traversed (use native directory
selection to retain relative paths). Known excluded directory entries send
only empty content placeholders. Other files are locally read only after
confirmation. ZIP internals are not claimed inspected until the server
performs the bounded, read-only preflight. Duplicate snapshots stop before
creation; users may open an exact existing revision or explicitly choose to
import again. Incomplete history also requires a second decision. Appends
require a selected project's latest version and leave prior snapshots intact.
There is no automatic build, installation, run, model call, or source change.
Only registered future runtime workflows may execute cases. Advanced project
management remains available for service registration. A failed write receipt
cannot silently trigger another upload; refresh registry first. Direct
single executable files remain static-only and do not recover source code.

The runtime problem view consumes the existing exact scoped card and source
reference. Source detail and planned edit context stay tied to the selected
revision and original file digest. A user-selected code span is checked
against the verified outer excerpt before the *first* impact-preview
request. The request carries exact path, span, original text, SHA-256 and
replacement, but no guessed outer symbol reference. The backend resolves a
unique innermost owner or rejects; display checks the returned exact file,
range, source hash, and before/after SHA-256. Static preview is not an
observed or verified runtime impact. No failed call is automatically retried.
The professional CodeInspector/Diff/ImpactGraph components are Role05
artifacts; the evidence viewer is Role04's verified artifact view. Ordinary
problem labels do not elevate an observed mismatch to a certified business
failure, or assign a business severity that was not collected. Problem and
evidence summaries are read-only, and old approved human judgments remain
separate from evidence. No source or evidence is sent to any model by this UI.

## Actual verification during Role03 development

- Original 1366×768 first-screen density assertion failed: zero full source
  lines visible, first line y=747.56px. Compact interim fix passed; final
  professional IDE with source tools and wrapped Diff: source first line
  y=505.64px, three complete verified source lines, both actual reference
  remove/add lines visible, scope strip 75.19px instead of approximately
  194px (~61% less height). Public demo order facts were 2125 vs independently
  expected 5500 cents, and another executed version measured 5500. No model
  or claimed real owner project.
- Login defect found by independent QA reproduced with personal native fields
  clearing when remember UI rerendered. Separate stage1 hotfix kept personal
  fields genuinely uncontrolled and the demo fixed/readonly; real browser
  verified remember on/off, help, native validity, single submit, persistent
  HttpOnly session cookie, failure clears password not username, login,
  logout, cross-window expiration. No native password manager cold-start
  claim.
- First integrated planned impact preview using outer function ref was
  conservatively rejected for a nested arrow function on the same source
  line. Kept first failure; new explicit row-scope selection above was
  independently accepted in the public fixture, no automatic retry. Original
  source was re-read after preview and unchanged. Returned nested callback
  relation is unknown, clearly distinct from the saved static direct and
  indirect impact paths.
- Real Chromium UI exercised personal/demo/legacy, source search and
  context, exact source plan Diff and preview graph, resize pointer and
  keyboard, focus mode, dark/light, 1920 and 1366 and effective 125%/150%
  widths, original verified screenshot opened in the evidence viewer,
  judgment persistence/history, dirty version switch refusal, demo reset,
  and no target-run or model request.
- Real authenticated personal import exercised invalid file type, excessive
  ZIP, duplicate case-insensitive paths, no pre-consent network write,
  directory upload with fake sensitive-file exclusion, duplicate history
  preflight/open without new write, ZIP append with preserved old version,
  duplicate ZIP member rejected during read-only preflight, synthetic program
  drop as a static-only snapshot, exact selected revision restoration after
  reload. Three actual successful imports, five explicit read-only preflights,
  one invalid ZIP rejected, no model/target execution. A follow-up compact
  duplicate-decision dialog focuses the decision heading, hides locked
  inputs, keeps both explicit choices on the first screen, and restores
  focus to directory selection on return. Expanded real checks include
  returning without a write and affirmatively reimporting the same synthetic
  snapshot after a second confirmation; theme restoration also checked.
- Original compiled-Vue problem-card scope/selection assertions 18/18 + 9/9,
  classic failure-analysis 6/6. Only precisely named child components were
  stubbed in the old compiled-SFC harness, whose legacy branch does not render
  new V6 children. New child controls tested via actual compiled browser UI.

Independent QA remains the release authority. This is not Windows browser/
native password manager acceptance, not actual AutoTest owner execution,
and not a claim that all imported projects, runtime environments, or business
requirements are supported. Pause/resume is deliberately unavailable rather
than represented as a working operation. Start opens the existing approved
case-selection execution workflow; stop submits only the actual existing
cancel API after an explicit user decision. Program-only imports cannot
locate unknown source code. The separate static-only review retains the
original static evidence rules; advanced and classic workflows remain
available.

Follow-up desktop polish retained the same Logo and minimum button hit
areas, reduced only toolbar padding/margin and workspace top spacing.
Actual 1366×768 central pane y=141.58px, first source line y=491.64px
(14px more reading space); all three verified source lines and both wrapped
Diff rows remained visible, scope strip 75.19px unchanged. Base metrics and
assertions were not reclassified. Duplicate decision gives the sole
same-configuration existing snapshot a primary action; a repeated import
remains an explicit separate button.

A further real import run exposed an intermittent preference restoration
race when a newly selected project was visible but its revisions were
still loading at immediate browser refresh. The first failed run remains
recorded. The fix remembers only the selected identifier already in the
verified project list (and revision/run identifiers only when their exact
scope is present in the corresponding verified list), then retrieves the
server state again on reload. No old data is restored from preferences.
An immediate-reload regression and an independent controlled held GET
for revisions both passed; no response payload changed. Theme preference
writes now happen synchronously for the current verified personal account.
