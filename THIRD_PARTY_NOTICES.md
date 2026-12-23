# Third-Party Notices

This repository incorporates material from the open-source projects listed below. Their original copyright notices and license texts are preserved below or in the linked package files.

The primary license for this repository is described in [`LICENSE`](./LICENSE). The notices below apply only to the specific portions of this repository that were adapted from each upstream project.

---

## 1. grill-me (from `mattpocock/skills`)

- **Upstream project:** [`mattpocock/skills`](https://github.com/mattpocock/skills)
- **Specific component:** [`skills/productivity/grill-me`](https://github.com/mattpocock/skills/tree/62f43a18177be6ec82da242e59ffbc490a4c22ea/skills/productivity/grill-me)
- **Author:** Matt Pocock
- **License:** MIT
- **Used in:**
  - [`skills/task-brief-creator/`](./skills/task-brief-creator/) — the Stage 4 user decision workflow is adapted from the `grill-me` skill.
  - [`skills/task-brief-creator-caveman/`](./skills/task-brief-creator-caveman/) — inherits the same Stage 4 decision workflow.

### License text

```
MIT License

Copyright (c) 2026 Matt Pocock

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. caveman (from `juliusbrussee/caveman`)

- **Upstream project:** [`juliusbrussee/caveman`](https://github.com/juliusbrussee/caveman)
- **Author:** Julius Brussee
- **License:** MIT (the terms of the pre-3.0.0 releases this skill adapts; 3.0.0 and later are Apache-2.0)
- **Used in:**
  - [`skills/task-brief-creator-caveman/`](./skills/task-brief-creator-caveman/) — the caveman full-mode prose-compression rules (article and filler removal, fragment-friendly patterns, Auto-Clarity carve-outs) are adapted from the upstream `caveman` skill.

### License text

```
MIT License

Copyright (c) 2026 Julius Brussee

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 3. skill-creator (from `anthropics/skills`)

- **Upstream project:** [`anthropics/skills`](https://github.com/anthropics/skills)
- **Specific component:** [`skills/skill-creator`](https://github.com/anthropics/skills/tree/main/skills/skill-creator)
- **License:** Apache-2.0
- **License text:** [`skills/skill-creator/LICENSE.txt`](./skills/skill-creator/LICENSE.txt), preserved from the upstream package
- **Used in:** [`skills/skill-creator/`](./skills/skill-creator/)
- **Local changes:** Adds one independent-candidate refinement pass after a complete draft, shared integration criteria, and routing back to the existing evaluation workflow.

---

## 4. ASVS 5.0.0 (from `OWASP/ASVS`)

- **Upstream project:** [`OWASP/ASVS`](https://github.com/OWASP/ASVS)
- **Specific component:** [`5.0/docs_en/OWASP_Application_Security_Verification_Standard_5.0.0_en.json`](https://github.com/OWASP/ASVS/blob/v5.0.0_release/5.0/docs_en/OWASP_Application_Security_Verification_Standard_5.0.0_en.json) at tag `v5.0.0_release`
- **Author:** The OWASP Foundation
- **Copyright:** Copyright © 2008-2025 The OWASP Foundation
- **License:** [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- **Used in:**
  - [`skills/code-security-audit/`](./skills/code-security-audit/) — `references/security_domains.md` reproduces the ASVS 5.0.0 requirement descriptions. That text is distributed under CC BY-SA 4.0. The changes are listed in [`skills/code-security-audit/THIRD_PARTY_NOTICES.md`](./skills/code-security-audit/THIRD_PARTY_NOTICES.md).

---

## 5. blender-skills (from `EL4CTEO/blender-skills` and `arjun988/blender-skills`)

- **Upstream projects:**
  - [`EL4CTEO/blender-skills`](https://github.com/EL4CTEO/blender-skills) — MIT
  - [`arjun988/blender-skills`](https://github.com/arjun988/blender-skills) — MIT
- **License texts:** [`skills/blender-gamedev/THIRD_PARTY_LICENSES.md`](./skills/blender-gamedev/THIRD_PARTY_LICENSES.md), preserved from both upstream packages
- **Used in:** [`skills/blender-gamedev/`](./skills/blender-gamedev/) — combines original Blender 5.3+ modeling guides and scripts with refactored script workflows and QA/budget checklist baselines adapted from the upstream projects.

---

## 6. OWASP Cheat Sheet Series (from `OWASP/CheatSheetSeries`)

- **Upstream project:** [`OWASP/CheatSheetSeries`](https://github.com/OWASP/CheatSheetSeries)
- **Specific component:** the cheat sheets published at [cheatsheetseries.owasp.org](https://cheatsheetseries.owasp.org/)
- **Author:** Cheat Sheets Series Team
- **Copyright:** Copyright © Cheat Sheets Series Team
- **License:** [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
- **Used in:**
  - [`skills/code-security-audit/`](./skills/code-security-audit/) — `references/remediation_patterns.md` and `references/vulnerability_patterns.md` adapt guidance from the cheat sheets. The adapted text is distributed under CC BY-SA 4.0. The changes are listed in [`skills/code-security-audit/THIRD_PARTY_NOTICES.md`](./skills/code-security-audit/THIRD_PARTY_NOTICES.md).
