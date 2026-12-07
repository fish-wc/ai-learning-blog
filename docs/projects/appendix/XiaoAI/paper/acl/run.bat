@echo off
chcp 65001 >nul
REM Compile acl_latex.tex (XeLaTeX + xeCJK for Chinese) with BibTeX.
REM Usage: double-click run.bat or run `run.bat` in a terminal.
cd /d "%~dp0"

echo === [1/4] XeLaTeX (pass 1) ===
xelatex -interaction=nonstopmode acl_latex.tex

echo === [2/4] BibTeX ===
bibtex acl_latex

echo === [3/4] XeLaTeX (pass 2) ===
xelatex -interaction=nonstopmode acl_latex.tex

echo === [4/4] XeLaTeX (pass 3, final) ===
xelatex -interaction=nonstopmode acl_latex.tex

echo.
echo === Done. Output: acl_latex.pdf ===
echo (Review acl_latex.log for any warnings.)
