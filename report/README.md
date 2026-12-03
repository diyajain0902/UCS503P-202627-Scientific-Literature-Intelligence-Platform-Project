# Project Report (LaTeX, TIET report class)

UCS503P project report for the Scientific Literature Intelligence Platform, written with the `tietreport` class
(v1.0.4, MIT licence, by R. B. Venkataramaiyer; vendored here as `tietreport.cls` with `tietreport-LICENSE.txt` so
the project compiles without depending on the TeX distribution's version).

## Build on Overleaf (the intended route)

Overleaf's free plan has a short compile-time limit. To stay well inside it, the three TikZ diagrams can be compiled
once, separately:

1. Zip the `report/` folder and import it with *New Project → Upload Project* (don't drop the zip into an existing
   project: it would not be unpacked).
2. **Diagrams:** *Menu* → **Main document: `figures.tex`**, **Compiler: pdfLaTeX** → *Recompile*. You get a
   3-page PDF, one diagram per page. Download it (*Download PDF*).
3. Upload that PDF into the project's top level and name it exactly **`figures.pdf`**.
4. **Report:** *Menu* → **Main document: `main.tex`** → *Recompile*. If references show as `[?]`, recompile once more
   (Overleaf runs Biber automatically).

`main.tex` includes the pages of `figures.pdf` when that file exists, and otherwise draws the TikZ diagrams itself,
which is slower but needs no extra step. If you change a diagram, repeat steps 2 and 3.

## Build locally

Requires a TeX distribution with pdfLaTeX, Biber and the packages listed at the top of `main.tex`
(TikZ, biblatex, listings, rotating, longtable, tabularx, booktabs, microtype, lmodern, csquotes).

```bash
cd report
latexmk -pdf main.tex
```

Or by hand: `pdflatex main`, `biber main`, `pdflatex main`, `pdflatex main`.

## Before submitting

- Replace the title-page placeholders in `main.tex`: `[GROUP NUMBER]`, `[YEAR]`, `[EVALUATION STAGE]`.
- Add a certificate or student declaration page only if the department requires one (see the comment in
  `main.tex`); none is included, so that nothing is signed or approved on anyone's behalf.
- Run the static checks: `python report/tools/check_report.py` from the repository root.

## Layout

| Path | Contents |
|------|----------|
| `main.tex` | Entry point: preamble, title page, front matter, chapter and appendix order |
| `figures.tex` | All diagrams, one per page; compile it to produce `figures.pdf` for `main.tex` |
| `frontmatter/` | Abstract |
| `chapters/01-…05-*.tex` | Chapters 1–5 (introduction and background; requirements and design; implementation; testing and evaluation; security, limitations and conclusion) |
| `figures/uml/*.tex` | **Editable UML sources** (TikZ): use case, class (domain model), sequence |
| `references.bib` | Bibliography (biblatex, Biber); every entry checked on 2026-10-09 |
| `tools/check_report.py` | Static checks (inputs, labels, citations, braces, environments, ASCII, escaping) |
| `VALIDATION.md` | What was and was not verified |

The UML diagrams are TikZ code compiled with the report, so the editable source and the rendered figure are the
same file. PlantUML was not used because no Java runtime or PlantUML installation was available and the team chose
the Overleaf-only route.

## Length

The report is limited to 16–25 pages including front matter and references. To meet it, chapters start on the next
page instead of the next odd page (`\@openrightfalse` in `main.tex`), the contents lists chapters and sections only,
and the bibliography is set in footnote size. Earlier versions (10 chapters, 4 appendices, 8 diagrams) are in the git
history.
