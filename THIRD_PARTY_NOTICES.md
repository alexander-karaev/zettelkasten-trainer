# Third-party notices

zettelkasten-trainer is released under the MIT License (see `LICENSE`). It uses the open-source components
below, each under its own license. All of them are permissive and compatible with MIT.

## Included in this repository

These files are copied into the repository, so their license travels with it.

| Component | Where | License |
|---|---|---|
| [KaTeX](https://katex.org) 0.18.6, including its fonts | `apps/web/public/vendor/katex/` | MIT, Copyright (c) 2013-2020 Khan Academy and other contributors. Full text in `apps/web/public/vendor/katex/LICENSE`. |

## Bundled into the built web app

`npm install` downloads these, and `npm run build` bundles them into `apps/web/dist/`. Each
package's full license text is in its folder under `apps/web/node_modules/`. If you distribute a
built copy of the web app, include these notices with it.

| Package | License |
|---|---|
| react, react-dom, scheduler | MIT, Copyright (c) Facebook, Inc. and its affiliates |
| @tanstack/react-query, @tanstack/query-core | MIT, Copyright (c) 2021-present Tanner Linsley |
| @radix-ui/react-slot, @radix-ui/react-tabs and their @radix-ui dependencies | MIT, Copyright (c) 2022 WorkOS |
| class-variance-authority | Apache-2.0, Copyright 2022 Joe Bell |
| clsx | MIT, Copyright (c) Luke Edwards |
| tailwind-merge | MIT, Copyright (c) 2021 Dany Castillo |
| d3-force, d3-dispatch, d3-quadtree, d3-timer | ISC, Copyright 2010-2021 Mike Bostock |
| dompurify | MPL-2.0 OR Apache-2.0 (used under Apache-2.0), (c) Cure53 and other contributors |
| lucide-react | ISC, Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT); all other copyright for Lucide is held by Lucide Contributors 2022 |
| marked | MIT, Copyright (c) 2018+ MarkedJS; Copyright (c) 2011-2018 Christopher Jeffrey |
| loose-envify | MIT, Copyright (c) 2015 Andres Suarez |
| js-tokens | MIT, Copyright (c) 2014-2018 Simon Lydell |

## Python packages

`pip install -r requirements.txt` downloads these; none are copied into this repository.

| Package | License |
|---|---|
| anthropic | MIT |
| openai | Apache-2.0 |
| fsrs (py-fsrs) | MIT |
| pillow | MIT-CMU (HPND) |
| uuid6 | MIT |
| pydantic, pydantic-core, annotated-types, typing-inspection | MIT |
| httpx, httpcore, httpx2, httpcore2, idna | BSD-3-Clause |
| anyio, h11, jiter, docstring-parser, truststore, exceptiongroup | MIT |
| sniffio | MIT OR Apache-2.0 |
| distro | Apache-2.0 |
| typing-extensions | PSF-2.0 |
| certifi | MPL-2.0 (used unmodified) |

## Development-only tools

Build and test tools (Vite, TypeScript, Tailwind CSS, Vitest, Playwright, and their dependencies)
are not part of the built app. They are under MIT, ISC, BSD, Apache-2.0, BlueOak-1.0.0 and MPL-2.0
licenses; caniuse-lite's browser data is CC-BY-4.0.

## Services

The app calls the Anthropic or OpenAI API, and optionally Dropbox, under your own account and each
provider's terms. No code from those services is included.
