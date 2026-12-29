# V6 personal workbench and offline demo — user workflow

## Personal entry

Open the formal local launcher address. The server determines personal, demo or legacy mode; URL choices cannot convert one into another. The first personal entry requires an explicit local owner account and 12–128 character password. Later entry uses a valid cookie or the standard native username/current-password form. The checkbox "在这台电脑记住我" controls the persistent local session (up to 8 hours); saving/autofill of credentials is managed by the browser, not ShipReady. Browser native password-manager cold-start auto-fill needs separate Windows/real browser verification; the headless acceptance verifies native form attributes, one explicit submit, valid session on reload, incorrect password, logout and session expiration, not saved credential auto-fill. Use browser password settings to delete or update the site's saved login; ShipReady never reads that storage.

The new problem-review workspace displays only records from the selected project, immutable revision and run. Pick a different version/run explicitly. The issue list orders evidence states, not fabricated fault severity. When no run is selected, static source review and feature tree are separate static candidates. A static finding is not an observed bug. The prior advanced and classic workflows remain available to authenticated personal users (knowledge documents, approved cases, execution, regression and historical data stay intact).

The issue detail reuses the V5 verified problem-card scope, source reference and retest comparison checks. Opaque source panes label candidate scope, not proven fault lines. Original facts, model/advisory suggestions, independent expected outcomes and actual retests remain distinct. Selecting a model profile does not authorize a dispatch; no automatic model call, source change, patch apply or cloud fallback. Human decisions are saved separately by exact project/revision/run/problem and optimistic version; navigation warns only on unsaved note changes, and an expired session clears current view state.

## 90-second isolated demo

1. Launch the separate offline demo; the server supplies demo mode. Public synthetic demo fields are prefilled, password masked, click "进入演示工作台" once.
2. The genuine local demo guide selects the sealed public synthetic order fixture's failing version and specific run. It shows actual amount 2125 vs declared expected 5500, labeled observed mismatch rather than formal business acceptance.
3. The center shows verified math.js candidate source (or, if the candidate index is unavailable, the separately verified immutable demo snapshot excerpt, explicitly not runtime attribution). The right shows the known, user-provided reference difference in a separate saved source version, not an AI patch or automated change.
4. Expand "复现步骤与已观察事实", "证据与实际截图" or "影响路径与回归". The screenshots are real run artifacts when downloadable; missing evidence is not replaced by an illustration.
5. "修改前后 · 真实版本对照" is opened on the selected matching comparison. The fixed same assertion actually changed from 2125 to 5500. This is a public synthetic fixture, not AutoTest validation and not proof of model patch effectiveness.
6. Choose "需要更多证据" or another judgment, add local notes, click "保存判断", reopen history. Reload preserves the server record. The demo allows judgment/reset only; project imports, new runs, model dispatch and advanced/legacy writable routes are hidden. "重置演示" clears only the separate demo judgments and restores initial selection. Exit revokes the demo session.

## Verified frontend slice

- Vue/Vite typecheck and production build passed.
- `frontend/qa/v6_login_issue_ui.py` used actual local Uvicorn backend and pinned sandboxed Chromium, fresh personal/demo/legacy stores, same-origin browser networking only. Three actual entry modes passed, including guide preselection, real source and verified change comparison, judgment persistence/history, unsaved scope cancel, demo reset/hidden write controls, light/dark and effective viewport widths 1920, 1366, 1092, 910. No model/target-run dispatch from demo UI.
- First browser attempt passed personal but lacked source candidates because its isolated test overlay omitted node_modules; preserved first outcome. Linked the pinned test dependencies and added a separately labeled file-manifest-verified demo snapshot path; second actual demo test reached real source/comparison/responsive checks but its test selector ambiguously matched two judgment buttons. Fixed exact selector; final full three-mode smoke passed. Final production build passed.
- Personal real password-manager save/autofill, Windows actual launcher/installed UI, actual AutoTest product runtime, and independent QA acceptance remain distinct verification activities.
- Community independent design reference uses checked MIT docs only (see v6-design-reference.md); no SF font or runtime external components added.
