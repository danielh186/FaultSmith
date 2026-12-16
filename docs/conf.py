# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Sphinx configuration for the faultsmith documentation."""

import ast
import os
import pathlib
import shutil
import sys
from datetime import date
from typing import Any

from sphinx.application import Sphinx
from sphinx.ext import apidoc

# -- Path setup --------------------------------------------------------------

_DOCS_DIR = pathlib.Path(__file__).resolve().parent
_SRC_DIR = (_DOCS_DIR / "../src").resolve()
_PKG_DIR = _SRC_DIR / "faultsmith"
sys.path.insert(0, str(_SRC_DIR))


# -- Run sphinx-apidoc -------------------------------------------------------

_API_DIR = _DOCS_DIR / "api"
if _API_DIR.exists():
    shutil.rmtree(_API_DIR)

apidoc.main(
    [
        "--implicit-namespaces",
        "-f",
        "-o",
        str(_API_DIR),
        str(_PKG_DIR),
        str(_PKG_DIR / "devices"),
        str(_PKG_DIR / "drivers"),
    ]
)


# -- Custom Device & Driver Page Generation ----------------------------------


def get_doc_title(file_path: str | os.PathLike[str]) -> str | None:
    """Return the ``__doc_title__`` constant of a Python file, if defined.

    Args:
        file_path: Path of the Python file to inspect.

    Returns:
        The value of ``__doc_title__``, or None if missing or unparsable.
    """
    try:
        tree = ast.parse(pathlib.Path(file_path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None

    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id == "__doc_title__"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    return node.value.value
    return None


def _has_python_sources(directory: pathlib.Path) -> bool:
    """Return True if ``directory`` contains at least one documentable Python file.

    Args:
        directory: Directory to inspect recursively.

    Returns:
        True if a Python module exists beneath ``directory``.
    """
    for _root, dirs, files in os.walk(directory):
        dirs[:] = [
            d for d in dirs if not d.startswith("__") and not d.endswith(".egg-info")
        ]
        if any(f.endswith(".py") for f in files):
            return True
    return False


def generate_rsts(base_name: str) -> None:
    """Generate reST pages for a package subtree under ``src/faultsmith``.

    Args:
        base_name: Subpackage name below ``src/faultsmith``, such as
            ``devices`` or ``drivers``.
    """
    base_name = base_name.strip("/")
    src_base_dir = _PKG_DIR / base_name
    docs_base_dir = _DOCS_DIR / base_name

    if docs_base_dir.exists():
        shutil.rmtree(docs_base_dir)

    if not src_base_dir.exists() or not _has_python_sources(src_base_dir):
        docs_base_dir.mkdir(parents=True, exist_ok=True)
        heading = base_name.capitalize()
        placeholder = f"{heading}\n" + "=" * len(heading) + "\n\n"
        placeholder += "No modules documented yet.\n"
        (docs_base_dir / "index.rst").write_text(placeholder, encoding="utf-8")
        return

    for root, dirs, files in os.walk(src_base_dir):
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith("__")
            and not d.endswith(".egg-info")
            and _has_python_sources(pathlib.Path(root) / d)
        ]

        rel_path = pathlib.Path(root).relative_to(src_base_dir)
        docs_target_dir = docs_base_dir / rel_path
        docs_target_dir.mkdir(parents=True, exist_ok=True)

        index_rst = docs_target_dir / "index.rst"
        is_top_level = rel_path == pathlib.Path(".")

        if is_top_level:
            module_path_parts = ["faultsmith", base_name]
            heading = base_name.capitalize()
        else:
            module_path_parts = ["faultsmith", base_name, *rel_path.parts]
            init_file = pathlib.Path(root) / "__init__.py"
            custom_title = get_doc_title(init_file) if init_file.exists() else None
            heading = (
                custom_title
                if custom_title
                else rel_path.name.replace("_", " ").title()
            )

        index_content = f"{heading}\n" + "=" * len(heading) + "\n\n"
        pkg_full_path = ".".join(module_path_parts)

        if "__init__.py" in files:
            index_content += f".. automodule:: {pkg_full_path}\n"
            index_content += "    :members:\n"
            index_content += "    :undoc-members:\n"
            index_content += "    :show-inheritance:\n\n"

        toctree_entries: list[str] = [f"{d}/index" for d in sorted(dirs)]

        py_files = [
            f for f in sorted(files) if f.endswith(".py") and not f.startswith("__")
        ]

        for filename in py_files:
            mod_name = filename[:-3]
            toctree_entries.append(mod_name)

            rst_file = docs_target_dir / f"{mod_name}.rst"
            mod_full_path = ".".join([*module_path_parts, mod_name])
            custom_title = get_doc_title(pathlib.Path(root) / filename)
            file_heading = (
                custom_title if custom_title else mod_name.replace("_", " ").title()
            )

            rst_content = f"{file_heading}\n" + "=" * len(file_heading) + "\n\n"
            rst_content += f".. automodule:: {mod_full_path}\n"
            rst_content += "    :members:\n"
            rst_content += "    :undoc-members:\n"
            rst_content += "    :show-inheritance:\n"
            rst_file.write_text(rst_content, encoding="utf-8")

        if toctree_entries:
            index_content += ".. toctree::\n    :maxdepth: 3\n\n"
            for entry in toctree_entries:
                index_content += f"    {entry}\n"

        if toctree_entries or "__init__.py" in files:
            index_rst.write_text(index_content, encoding="utf-8")


generate_rsts("devices")
generate_rsts("drivers")


# -- Sphinx Hooks ------------------------------------------------------------


def autodoc_process_docstring(
    app: Sphinx,
    what: str,
    name: str,
    obj: Any,
    options: dict[str, Any],
    lines: list[str],
) -> None:
    """Strip the summary line from module docstrings during autodoc rendering.

    Args:
        app: The Sphinx application object.
        what: Type of object being documented (for example, ``"module"``).
        name: Fully qualified name of the documented object.
        obj: The Python object being documented.
        options: Active autodoc directive options.
        lines: Docstring lines, modified in place.
    """
    if what == "module" and len(lines) > 1:
        if lines[1].strip() == "":
            del lines[0:2]
        else:
            del lines[0:1]


def autodoc_skip_member(
    app: Sphinx,
    what: str,
    name: str,
    obj: Any,
    skip: bool,
    options: dict[str, Any],
) -> bool:
    """Skip SQLAlchemy ``DeclarativeBase`` metadata/registry descriptors.

    SQLAlchemy's ``DeclarativeBase.metadata`` docstring contains internal
    ``:ref:`` targets (such as ``orm_declarative_metadata``) that cannot
    resolve without SQLAlchemy's own Sphinx inventory.

    Args:
        app: The Sphinx application object.
        what: Type of object being documented.
        name: Name of the member under consideration.
        obj: The member object itself.
        skip: Current skip decision from autodoc.
        options: Active autodoc directive options.

    Returns:
        ``True`` to omit the member from generated docs, otherwise ``skip``.
    """
    if name in {"metadata", "registry"} and type(obj).__module__.startswith(
        "sqlalchemy."
    ):
        return True
    return skip


def setup(app: Sphinx) -> None:
    """Register autodoc docstring processing hooks.

    Args:
        app: The Sphinx application object.
    """
    app.connect("autodoc-process-docstring", autodoc_process_docstring)
    app.connect("autodoc-skip-member", autodoc_skip_member)


# -- General Configuration ---------------------------------------------------

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.coverage",
    "sphinx.ext.doctest",
    "sphinx.ext.ifconfig",
    "sphinx.ext.intersphinx",
    "sphinx.ext.mathjax",
    "sphinx.ext.napoleon",
    "sphinx.ext.todo",
    "sphinx.ext.viewcode",
]

autodoc_default_options = {
    "members": True,
    # Skip what GUI and thread classes inherit: the standard library docstrings
    # of these bases are not valid reST.
    "inherited-members": "object,Tk,Frame,Misc,Wm,Pack,Place,Grid,Thread",
    "show-inheritance": True,
    "member-order": "bysource",
}
autodoc_typehints = "signature"

autoclass_content = "both"
napoleon_google_docstring = True
napoleon_numpy_docstring = False
napoleon_include_init_with_doc = False
napoleon_use_rtype = True

source_suffix = ".rst"
master_doc = "index"

project = "faultsmith"
_copyright_start = 2025
_copyright_end = date.today().year
_copyright_years = (
    str(_copyright_start)
    if _copyright_end == _copyright_start
    else f"{_copyright_start}–{_copyright_end}"
)
copyright = f"{_copyright_years}, Daniel Hahn"

try:
    from faultsmith import __version__ as version
except ImportError:
    version = ""

if not version or version.lower() == "unknown":
    version = os.getenv("READTHEDOCS_VERSION", "unknown")

release = version

exclude_patterns = ["_build", "Thumbs.db", ".DS_Store", ".venv"]
pygments_style = "sphinx"
todo_emit_warnings = True


# -- HTML Output -------------------------------------------------------------

html_theme = "sphinx_rtd_theme"
html_theme_options = {
    "navigation_depth": 3,
    "collapse_navigation": True,
}
html_static_path = ["_static"]
html_css_files = ["custom.css"]
htmlhelp_basename = "faultsmith-doc"


# -- LaTeX Output ------------------------------------------------------------

latex_documents = [
    ("index", "user_guide.tex", "faultsmith Documentation", "Daniel Hahn", "manual"),
]


# -- Intersphinx Mapping -----------------------------------------------------

_python_version = f"{sys.version_info.major}.{sys.version_info.minor}"
intersphinx_mapping = {
    "python": (f"https://docs.python.org/{_python_version}", None),
    "sphinx": ("https://www.sphinx-doc.org/en/master", None),
}
