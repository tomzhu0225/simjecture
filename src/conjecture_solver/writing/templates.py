"""Built-in LaTeX document templates and sample paper seeding."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .paths import _atomic_write_text, _sha256_bytes, resolve_writing_path
from .reviews import _latex_escape
from .snapshots import create_snapshot
from .toolchain import _has_revtex42, detect_writing_toolchain
from .types import _facade_attr


def _template_contents() -> dict[str, dict[str, Any]]:
    detect_tc = _facade_attr("detect_writing_toolchain", detect_writing_toolchain)
    tc = detect_tc()
    cjk_fonts = tc.get("cjk_fonts") or []
    use_revtex = _has_revtex42()
    if use_revtex:
        physics_tex = (
            "\\documentclass[aip,pop,reprint]{revtex4-2}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
            "\\begin{document}\n"
            "\\title{Scaling Analysis of Sheared-Flow Plasma Stability}\n"
            "\\author{Author Name}\n"
            "\\affiliation{Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{abstract}\n"
            "Concise summary of the physical question, numerical method, and main scaling result.\n"
            "\\end{abstract}\n"
            "\\maketitle\n\n"
            "\\section{Introduction}\n"
            "We analyze the normalized growth rate $\\gamma \\tau_A$ as a function of\n"
            "dimensionless shear $S = (a / v_A)\\,\\partial v_z / \\partial r$.\n\n"
            "\\section{Numerical Method and Results}\n"
            "\\begin{equation}\n"
            "  \\gamma \\tau_A = \\gamma_0 \\tau_A \\left[1 - (S / S_c)^2\\right]^{1/2}.\n"
            "\\end{equation}\n\n"
            "\\section{Discussion}\n"
            "Insert figures from completed experiments directly from the left panel.\n"
            "\\end{document}\n"
        )
    else:
        physics_tex = (
            "\\documentclass[10pt,twocolumn]{article}\n"
            "\\usepackage[margin=0.8in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
            "\\title{\\textbf{Scaling Analysis of Sheared-Flow Plasma Stability}}\n"
            "\\author{Author Name \\\\ \\small Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\begin{abstract}\n"
            "Concise summary of the physical question, numerical method, and main scaling result.\n"
            "\\end{abstract}\n\n"
            "\\section{Introduction}\n"
            "We analyze the normalized growth rate $\\gamma \\tau_A$ as a function of\n"
            "dimensionless shear $S = (a / v_A)\\,\\partial v_z / \\partial r$.\n\n"
            "\\section{Results}\n"
            "\\begin{equation}\n"
            "  \\gamma \\tau_A = \\gamma_0 \\tau_A \\left[1 - (S / S_c)^2\\right]^{1/2}.\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
    if cjk_fonts:
        cjk_font = cjk_fonts[0]
        cjk_font_tex = _latex_escape(cjk_font)
        cjk_tex = (
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,hyperref}\n"
            "\\usepackage{xeCJK}\n"
            f"\\setCJKmainfont{{{cjk_font}}}\n\n"
            "\\title{计算物理技术报告}\n"
            "\\author{Simjecture 研究工作台}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{摘要与背景}\n"
            "本模板使用 \\texttt{xeCJK} 与本机已检测字体 "
            f"\\texttt{{{cjk_font_tex}}} 编译，适用于中文技术报告与实验笔记。\n\n"
            "\\section{数值结果}\n"
            "\\begin{equation}\n"
            "  \\frac{\\partial \\mathbf{B}}{\\partial t} = "
            "\\nabla \\times (\\mathbf{v} \\times \\mathbf{B}) + \\eta \\nabla^2 \\mathbf{B}.\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
        cjk_note = f"Uses xeCJK with detected font '{cjk_font}' (requires Tectonic or XeLaTeX)."
    else:
        cjk_tex = (
            "% Note: No system CJK fonts were detected via fc-list.\n"
            "% Install Noto CJK / Fandol fonts and uncomment xeCJK lines below.\n"
            "\\documentclass[11pt]{article}\n"
            "\\usepackage[margin=1in]{geometry}\n"
            "\\usepackage{amsmath,amssymb,graphicx,booktabs,hyperref}\n"
            "% \\usepackage{xeCJK}\n"
            "% \\setCJKmainfont{Noto Serif CJK SC}\n\n"
            "\\title{Technical Note / Chinese Report Template}\n"
            "\\author{Simjecture Research Workspace}\n"
            "\\date{\\today}\n\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{Overview}\n"
            "Install a CJK OpenType font and enable \\texttt{xeCJK} for Chinese typesetting.\n"
            "\\end{document}\n"
        )
        cjk_note = "No CJK fonts detected via fc-list; created portable fallback note."
    return {
        "blank_article": {
            "id": "blank_article",
            "name": "Blank Scientific Article",
            "default_filename": "main.tex",
            "description": "Clean single-column article with math, figures, and tables.",
            "note": "Compatible with Tectonic, pdfLaTeX, and XeLaTeX.",
            "content": (
                "\\documentclass[11pt]{article}\n"
                "\\usepackage[margin=1in]{geometry}\n"
                "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
                "\\title{Untitled Scientific Article}\n"
                "\\author{Author Name}\n"
                "\\date{\\today}\n\n"
                "\\begin{document}\n"
                "\\maketitle\n"
                "\\begin{abstract}\n"
                "Write a concise summary of your hypothesis, methods, and key findings.\n"
                "\\end{abstract}\n\n"
                "\\section{Introduction}\n"
                "State the scientific problem and prior context.\n\n"
                "\\section{Methods}\n"
                "Describe governing equations, discretization, and validation controls.\n\n"
                "\\section{Results}\n"
                "Summarize quantitative outcomes and reference linked simulation figures.\n\n"
                "\\section{Conclusion}\n"
                "Summarize validated claims and open questions.\n"
                "\\end{document}\n"
            ),
        },
        "physics_paper": {
            "id": "physics_paper",
            "name": "Physics Paper (Two-Column)",
            "default_filename": "paper.tex",
            "description": (
                "Two-column REVTeX 4.2 (AIP) manuscript."
                if use_revtex
                else "Two-column physics article (REVTeX fallback)."
            ),
            "note": "Uses revtex4-2" if use_revtex else "Uses portable two-column article class.",
            "content": physics_tex,
        },
        "response_letter": {
            "id": "response_letter",
            "name": "Response to Reviewers Letter",
            "default_filename": "response_letter.tex",
            "description": "Point-by-point referee response template with quoted comments.",
            "note": "Works with the Reviews drawer.",
            "content": (
                "\\documentclass[11pt]{article}\n"
                "\\usepackage[margin=1in]{geometry}\n"
                "\\usepackage{amsmath,amssymb,xcolor,booktabs,hyperref}\n"
                "\\setlength{\\parindent}{0pt}\n"
                "\\setlength{\\parskip}{0.6em}\n\n"
                "\\definecolor{refquote}{RGB}{75,85,99}\n"
                "\\definecolor{respaccent}{RGB}{67,56,202}\n\n"
                "\\begin{document}\n"
                "{\\Large\\bfseries Response to Reviewers}\\par\n"
                "\\vspace{0.5em}\n"
                "Dear Editor and Reviewers,\\par\n"
                "We thank the reviewers for their constructive comments. Below we address each\n"
                "point verbatim and summarize all corresponding manuscript revisions.\n\n"
                "\\section*{Reviewer 1}\n"
                "\\textbf{Comment 1.1:}\n"
                "{\\color{refquote}\\itshape Paste verbatim referee comment here.}\n\n"
                "\\textbf{\\color{respaccent}Response:}\n"
                "Describe the new simulation, analysis, or text clarification here.\n"
                "\\end{document}\n"
            ),
        },
        "chinese_report": {
            "id": "chinese_report",
            "name": "Technical Note / Chinese Report",
            "default_filename": "report_zh.tex",
            "description": "Chinese/bilingual technical report using xeCJK when fonts exist.",
            "note": cjk_note,
            "content": cjk_tex,
        },
    }


def list_templates() -> list[dict[str, Any]]:
    """Return metadata for built-in scientific document templates."""
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "default_filename": item["default_filename"],
            "description": item["description"],
            "note": item["note"],
        }
        for item in _template_contents().values()
    ]


def create_from_template(
    files_root: str | Path,
    template_id: str,
    filename: str | None = None,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create a document inside ``files_root`` from one of the built-in templates."""
    templates = _template_contents()
    if template_id not in templates:
        raise ValueError(f"Unknown template: {template_id!r}")
    tpl = templates[template_id]
    target_name = (filename or tpl["default_filename"]).strip()
    if not target_name.endswith(".tex"):
        target_name += ".tex"
    resolved, clean_rel = resolve_writing_path(files_root, target_name, must_exist=False)
    if resolved.exists() and not overwrite:
        raise ValueError(f"File already exists: {clean_rel}")
    content = tpl["content"]
    _atomic_write_text(resolved, content)
    return {
        "path": clean_rel,
        "template_id": template_id,
        "bytes": len(content.encode("utf-8")),
        "sha256": _sha256_bytes(content.encode("utf-8")),
        "content": content,
    }


def _generate_sample_figure(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np

        s = np.linspace(0.0, 1.0, 120)
        g_wall2 = 0.42 * np.sqrt(np.clip(1.0 - (s / 0.85) ** 2, 0.0, 1.0))
        g_wall4 = 0.39 * np.sqrt(np.clip(1.0 - (s / 0.92) ** 2, 0.0, 1.0))
        fig, ax = plt.subplots(figsize=(5.2, 3.2), dpi=160)
        ax.plot(s, g_wall2, color="#4f46e5", lw=2.2, label=r"$r_w/a = 2.0$")
        ax.plot(s, g_wall4, color="#0ea5e9", lw=2.2, ls="--", label=r"$r_w/a = 4.0$")
        ax.set_xlabel(r"Normalized shear $S = (a/v_A)\,\partial v_z/\partial r$")
        ax.set_ylabel(r"Growth rate $\gamma \tau_A$")
        ax.set_title("Sheared-Flow Z-Pinch Stabilization Scan")
        ax.grid(True, alpha=0.25)
        ax.legend(frameon=False)
        fig.tight_layout()
        fig.savefig(target, dpi=160)
        plt.close(fig)
        return
    except Exception:
        pass
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 380), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([50, 30, 600, 330], outline=(79, 70, 229), width=2)
    draw.line([(60, 310), (220, 220), (420, 130), (580, 90)], fill=(79, 70, 229), width=4)
    img.save(target, format="PNG")


def seed_sample_paper(files_root: str | Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Create a ready-to-compile sample paper, bibliography, figure, and initial snapshot."""
    tex_path, tex_rel = resolve_writing_path(files_root, "main.tex", must_exist=False)
    bib_path, bib_rel = resolve_writing_path(files_root, "refs.bib", must_exist=False)
    fig_path, fig_rel = resolve_writing_path(
        files_root, "figures/scaling_curve.png", must_exist=False
    )
    if tex_path.exists() and not overwrite:
        return {
            "seeded": False,
            "tex_relpath": tex_rel,
            "files": [tex_rel],
            "note": "main.tex already exists",
        }
    _generate_sample_figure(fig_path)
    bib_text = (
        "@article{shumlak1995,\n"
        "  author = {Shumlak, U. and Hartman, C. W.},\n"
        "  title = {Sheared flow stabilization of the $m=1$ kink mode in Z pinches},\n"
        "  journal = {Phys. Rev. Lett.},\n"
        "  volume = {75},\n"
        "  pages = {3285--3288},\n"
        "  year = {1995}\n"
        "}\n"
    )
    tex_text = (
        "\\documentclass[11pt]{article}\n"
        "\\usepackage[margin=0.95in]{geometry}\n"
        "\\usepackage{amsmath,amssymb,graphicx,booktabs,xcolor,hyperref}\n\n"
        "\\title{Sheared-Flow Z-Pinch Stabilization Across Conducting-Wall Radii}\n"
        "\\author{Simjecture Scientific Writing Preview}\n"
        "\\date{\\today}\n\n"
        "\\begin{document}\n"
        "\\maketitle\n"
        "\\begin{abstract}\n"
        "We evaluate linear kink-mode suppression in sheared-flow Z-pinches as a function\n"
        "of conducting-wall radius ratio $r_w/a$ and velocity shear $S$.\n"
        "\\end{abstract}\n\n"
        "\\section{Introduction}\n"
        "Axial velocity shear stabilizes ideal MHD kink instabilities once the dimensionless\n"
        "shear exceeds a critical threshold $S_c$ \\cite{shumlak1995}.\n\n"
        "\\section{Scaling Model}\n"
        "\\begin{equation}\n"
        "  \\gamma \\tau_A = \\gamma_0 \\tau_A "
        "\\left[1 - \\left(\\frac{S}{S_c}\\right)^2\\right]^{1/2}.\n"
        "\\end{equation}\n\n"
        "\\begin{figure}[h]\n"
        "  \\centering\n"
        "  \\includegraphics[width=0.78\\linewidth]{figures/scaling_curve.png}\n"
        "  \\caption{Normalized kink growth rate versus velocity shear for two wall ratios.}\n"
        "  \\label{fig:scaling}\n"
        "\\end{figure}\n\n"
        "\\section{Summary Table}\n"
        "\\begin{table}[h]\n"
        "  \\centering\n"
        "  \\caption{Baseline simulation parameters.}\n"
        "  \\begin{tabular}{lccc}\n"
        "    \\toprule\n"
        "    Case & $r_w/a$ & $\\gamma_0 \\tau_A$ & $S_c$ \\\\\n"
        "    \\midrule\n"
        "    Close wall & 2.0 & 0.42 & 0.85 \\\\\n"
        "    Wide wall  & 4.0 & 0.39 & 0.92 \\\\\n"
        "    \\bottomrule\n"
        "  \\end{tabular}\n"
        "\\end{table}\n\n"
        "\\bibliographystyle{unsrt}\n"
        "\\bibliography{refs}\n"
        "\\end{document}\n"
    )
    _atomic_write_text(bib_path, bib_text)
    _atomic_write_text(tex_path, tex_text)
    snap = create_snapshot(
        files_root, "v0-initial", description="Initial seeded sample paper", overwrite=True
    )
    return {
        "seeded": True,
        "tex_relpath": tex_rel,
        "files": [tex_rel, bib_rel, fig_rel],
        "snapshot": snap["name"],
    }
