# Copyright 2025 Daniel Hahn
"""Sphinx configuration for the faultsmith documentation."""

# This file is execfile()d with the current directory set to its containing dir.
#
# This file only contains a selection of the most common options. For a full
# list see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html
#
# All configuration values have a default; values that are commented out
# serve to show the default.

import ast
import os
import pathlib
import shutil
import sys
from datetime import date
from typing import Any

from sphinx.application import Sphinx

# -- Path setup --------------------------------------------------------------

__location__ = os.path.dirname(__file__)

# If extensions (or modules to document with autodoc) are in another directory,
# add these directories to sys.path here. If the directory is relative to the
# documentation root, use os.path.abspath to make it absolute, like shown here.
sys.path.insert(0, os.path.join(__location__, "../src"))

# -- Run sphinx-apidoc -------------------------------------------------------
# This hack is necessary since RTD does not issue `sphinx-apidoc` before running
# `sphinx-build -b html . _build/html`. See Issue:
# https://github.com/readthedocs/readthedocs.org/issues/1139
# DON'T FORGET: Check the box "Install your project inside a virtualenv using
# setup.py install" in the RTD Advanced Settings.
# Additionally it helps us to avoid running apidoc manually

from sphinx.ext import apidoc

output_dir = os.path.join(__location__, "api")
module_dir = os.path.join(__location__, "../src/faultsmith")
try:
    shutil.rmtree(output_dir)
except FileNotFoundError:
    pass

try:
    import sphinx

    cmd_line = f"sphinx-apidoc --implicit-namespaces -f -o {output_dir} {module_dir}"

    args = cmd_line.split(" ")
    if tuple(sphinx.__version__.split(".")) >= ("1", "7"):
        # This is a rudimentary parse_version to avoid external dependencies
        args = args[1:]

    apidoc.main(args)
except Exception as e:
    print(f"Running `sphinx-apidoc` failed!\n{e}")


# -- Custom Device & Driver Page Generation -------------------------------------------
src_root_dir = (pathlib.Path(__location__) / "../src/faultsmith").resolve()
docs_root_dir = pathlib.Path(__location__).resolve()


def get_doc_title(file_path: str | os.PathLike[str]) -> str | None:
    """Return the ``__doc_title__`` constant of a Python file, if defined.

    Args:
        file_path: Path of the Python file to inspect.

    Returns:
        The value of ``__doc_title__``, or None if it is missing or the file
        cannot be parsed.
    """
    try:
        tree = ast.parse(pathlib.Path(file_path).read_text())
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "__doc_title__":
                        if isinstance(node.value, ast.Constant) and isinstance(
                            node.value.value, str
                        ):
                            return node.value.value
    except Exception:
        pass
    return None


def generate_rsts(base_name: str) -> None:
    """Generate reST pages for a package subtree under ``src/faultsmith``.

    Args:
        base_name: Name of the subpackage below ``src/faultsmith``, for example
            ``devices`` or ``drivers``.
    """
    # base_name might contain trailing slashes due to user edits, so strip it
    base_name = base_name.strip("/")
    src_base_dir = src_root_dir / base_name
    docs_base_dir = docs_root_dir / base_name

    if not src_base_dir.exists():
        return

    if docs_base_dir.exists():
        shutil.rmtree(docs_base_dir)

    for root, dirs, files in os.walk(src_base_dir):
        # Filter out __pycache__, .egg-info, and 'abstract'
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith("__")
            and not d.endswith(".egg-info")
            and d != "abstract"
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
            module_path_parts = ["faultsmith", base_name] + list(rel_path.parts)
            # Try to get heading from __init__.py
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

        index_content += ".. toctree::\n    :maxdepth: 3\n\n"

        has_items = False

        for d in sorted(dirs):
            index_content += f"    {d}/index\n"
            has_items = True

        py_files = [
            f for f in sorted(files) if f.endswith(".py") and not f.startswith("__")
        ]
        # Also filter out abstract.py just in case, though it's a directory usually
        py_files = [f for f in py_files if f != "abstract.py"]

        for f in py_files:
            mod_name = f[:-3]
            index_content += f"    {mod_name}\n"
            has_items = True

            rst_file = docs_target_dir / f"{mod_name}.rst"
            mod_full_path = ".".join(module_path_parts + [mod_name])

            # Try to get heading from module file
            py_file = pathlib.Path(root) / f
            custom_title = get_doc_title(py_file)
            file_heading = (
                custom_title if custom_title else mod_name.replace("_", " ").title()
            )

            rst_content = f"{file_heading}\n" + "=" * len(file_heading) + "\n\n"
            rst_content += f".. automodule:: {mod_full_path}\n"
            rst_content += "    :members:\n"
            rst_content += "    :undoc-members:\n"
            rst_content += "    :show-inheritance:\n"

            rst_file.write_text(rst_content)

        # Write index.rst except for the top level (to avoid the redundant
        # navigation level)
        if not is_top_level and (has_items or "__init__.py" in files):
            index_rst.write_text(index_content)


generate_rsts("devices")
generate_rsts("drivers")
print("Generated nested documentation for devices and drivers.", file=sys.stderr)


def setup(app: Sphinx) -> None:
    """Register the custom CSS file and the autodoc docstring hook.

    Args:
        app: The Sphinx application object.
    """
    app.add_css_file("custom.css")  # Ignored by RTD template
    app.connect("autodoc-process-docstring", autodoc_process_docstring)


# Custom css file
html_css_files = [
    "custom.css",
]


def autodoc_process_docstring(
    app: Sphinx,
    what: str,
    name: str,
    obj: Any,
    options: dict[str, Any],
    lines: list[str],
) -> None:
    """Processing hook for autodoc docstrings.

    Performs the following postprocessing functions, allowing the docstrings in the code
    to remain linter-compliant:

    * Remove summary line from module (top of file docstrings)

    Args:
        app: The Sphinx application object.
        what: The type of object being documented, such as ``module``.
        name: The fully qualified name of the object.
        obj: The object being documented.
        options: The autodoc options in effect.
        lines: The docstring lines, modified in place.
    """
    # Remove summary line from module (top of file) docstring
    if what == "module" and len(lines) > 1:
        # Check if the second line is blank (standard D205 formatting)
        # We remove the summary (lines[0]) and the blank line (lines[1])
        if lines[1].strip() == "":
            del lines[0:2]
        else:
            # Fallback if there is no blank line, just remove the first line
            del lines[0:1]


# -- General configuration ---------------------------------------------------

# If your documentation needs a minimal Sphinx version, state it here.
# needs_sphinx = '1.0'

# Add any Sphinx extension module names here, as strings. They can be extensions
# coming with Sphinx (named 'sphinx.ext.*') or your custom ones.
extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.intersphinx",
    "sphinx.ext.todo",
    "sphinx.ext.autosummary",
    "sphinx.ext.viewcode",
    "sphinx.ext.coverage",
    "sphinx.ext.doctest",
    "sphinx.ext.ifconfig",
    "sphinx.ext.mathjax",
    "sphinx.ext.napoleon",
]

autodoc_default_options = {
    "members": True,
    "inherited-members": True,
    "show-inheritance": True,
    "member-order": "bysource",  # do not order class members alphabetically
}
autodoc_typehints = "signature"  # signature | description | none

# For classes include docstrings from class definition and __init__ method
autoclass_content = "both"
napoleon_google_docstring = True
napoleon_numpy_docstring = False
napoleon_include_init_with_doc = False
napoleon_use_rtype = (
    True  # Tell Napoleon NOT to create a separate "Return type" section
)

# napoleon_use_ivar = True
# Generates simple list of attributes instead of class attributes for
# attributes section in class docstrings

# Add any paths that contain templates here, relative to this directory.
templates_path = ["_templates"]

# The suffix of source filenames.
source_suffix = ".rst"

# The encoding of source files.
# source_encoding = 'utf-8-sig'

# The master toctree document.
master_doc = "index"

# General information about the project.
project = "faultsmith"
# Start year is fixed; the end year is the year of the docs build. If both are
# the same (built in 2025), only one year is shown.
_copyright_start = 2025
_copyright_end = date.today().year
_copyright_years = (
    str(_copyright_start)
    if _copyright_end == _copyright_start
    else f"{_copyright_start}–{_copyright_end}"
)
copyright = f"{_copyright_years}, Daniel Hahn"

# The version info for the project you're documenting, acts as replacement for
# |version| and |release|, also used in various other places throughout the
# built documents.
#
# version: The short X.Y version.
# release: The full version, including alpha/beta/rc tags.
# If you don’t need the separation provided between version and release,
# just set them both to the same value.
try:
    from faultsmith import __version__ as version
except ImportError:
    version = ""

if not version or version.lower() == "unknown":
    version = os.getenv("READTHEDOCS_VERSION", "unknown")  # automatically set by RTD

release = version

# The language for content autogenerated by Sphinx. Refer to documentation
# for a list of supported languages.
# language = None

# There are two options for replacing |today|: either, you set today to some
# non-false value, then it is used:
# today = ''
# Else, today_fmt is used as the format for a strftime call.
# today_fmt = '%B %d, %Y'

# List of patterns, relative to source directory, that match files and
# directories to ignore when looking for source files.
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store", ".venv"]

# The reST default role (used for this markup: `text`) to use for all documents.
# default_role = None

# If true, '()' will be appended to :func: etc. cross-reference text.
# add_function_parentheses = True

# If true, the current module name will be prepended to all description
# unit titles (such as .. function::).
# add_module_names = True

# If true, sectionauthor and moduleauthor directives will be shown in the
# output. They are ignored by default.
# show_authors = False

# The name of the Pygments (syntax highlighting) style to use.
pygments_style = "sphinx"

# A list of ignored prefixes for module index sorting.
# modindex_common_prefix = []

# If true, keep warnings as "system message" paragraphs in the built documents.
# keep_warnings = False

# If this is True, todo emits a warning for each TODO entries. The default is False.
todo_emit_warnings = True


# -- Options for HTML output -------------------------------------------------

# The theme to use for HTML and HTML Help pages.  See the documentation for
# a list of builtin themes.
# html_theme = "alabaster"
html_theme = "sphinx_rtd_theme"

# Theme options are theme-specific and customize the look and feel of a theme
# further.  For a list of options available for each theme, see the
# documentation.
# html_theme_options = { # for alabaster not for readthedocs
#     "sidebar_width": "300px",
#     "page_width": "1200px"
# }
html_theme_options = {
    "navigation_depth": 3,
    "collapse_navigation": True,
}

# Add any paths that contain custom themes here, relative to this directory.
# html_theme_path = []

# The name for this set of Sphinx documents.  If None, it defaults to
# "<project> v<release> documentation".
# html_title = None

# A shorter title for the navigation bar.  Default is the same as html_title.
# html_short_title = None

# The name of an image file (relative to this directory) to place at the top
# of the sidebar.
# html_logo = ""

# The name of an image file (within the static path) to use as favicon of the
# docs.  This file should be a Windows icon file (.ico) being 16x16 or 32x32
# pixels large.
# html_favicon = None

# Add any paths that contain custom static files (such as style sheets) here,
# relative to this directory. They are copied after the builtin static files,
# so a file named "default.css" will overwrite the builtin "default.css".
html_static_path = ["_static"]

# If not '', a 'Last updated on:' timestamp is inserted at every page bottom,
# using the given strftime format.
# html_last_updated_fmt = '%b %d, %Y'

# If true, SmartyPants will be used to convert quotes and dashes to
# typographically correct entities.
# html_use_smartypants = True

# Custom sidebar templates, maps document names to template names.
# html_sidebars = {}

# Additional templates that should be rendered to pages, maps page names to
# template names.
# html_additional_pages = {}

# If false, no module index is generated.
# html_domain_indices = True

# If false, no index is generated.
# html_use_index = True

# If true, the index is split into individual pages for each letter.
# html_split_index = False

# If true, links to the reST sources are added to the pages.
# html_show_sourcelink = True

# If true, "Created using Sphinx" is shown in the HTML footer. Default is True.
# html_show_sphinx = True

# If true, "(C) Copyright ..." is shown in the HTML footer. Default is True.
# html_show_copyright = True

# If true, an OpenSearch description file will be output, and all pages will
# contain a <link> tag referring to it.  The value of this option must be the
# base URL from which the finished HTML is served.
# html_use_opensearch = ''

# This is the file name suffix for HTML files (e.g. ".xhtml").
# html_file_suffix = None

# Output file base name for HTML help builder.
htmlhelp_basename = "faultsmith-doc"


# -- Options for LaTeX output ------------------------------------------------

latex_elements = {
    # The paper size ("letterpaper" or "a4paper").
    # "papersize": "letterpaper",
    # The font size ("10pt", "11pt" or "12pt").
    # "pointsize": "10pt",
    # Additional stuff for the LaTeX preamble.
    # "preamble": "",
}

# Grouping the document tree into LaTeX files. List of tuples
# (source start file, target name, title, author, documentclass [howto/manual]).
latex_documents = [
    ("index", "user_guide.tex", "faultsmith Documentation", "Daniel Hahn", "manual")
]

# The name of an image file (relative to this directory) to place at the top of
# the title page.
# latex_logo = ""

# For "manual" documents, if this is true, then toplevel headings are parts,
# not chapters.
# latex_use_parts = False

# If true, show page references after internal links.
# latex_show_pagerefs = False

# If true, show URL addresses after external links.
# latex_show_urls = False

# Documents to append as an appendix to all manuals.
# latex_appendices = []

# If false, no module index is generated.
# latex_domain_indices = True

# -- External mapping --------------------------------------------------------
python_version = ".".join(map(str, sys.version_info[0:2]))
intersphinx_mapping = {
    "sphinx": ("https://www.sphinx-doc.org/en/master", None),
    "python": ("https://docs.python.org/" + python_version, None),
    "matplotlib": ("https://matplotlib.org", None),
    "numpy": ("https://numpy.org/doc/stable", None),
    "sklearn": ("https://scikit-learn.org/stable", None),
    "pandas": ("https://pandas.pydata.org/pandas-docs/stable", None),
    "scipy": ("https://docs.scipy.org/doc/scipy/reference", None),
    "setuptools": ("https://setuptools.pypa.io/en/stable/", None),
    "pyscaffold": ("https://pyscaffold.org/en/stable", None),
    "chipwhisperer": ("https://chipwhisperer.readthedocs.io/en/latest", None),
    "chipshouter": ("https://chipshouter.readthedocs.io/en/latest", None),
}

print(f"loading configurations for {project} {version} ...", file=sys.stderr)
