"""Sandbox-only: record what every saved chart actually contains (title, axis labels, marks).

Python imports `sitecustomize` automatically at start-up. This hook wraps
matplotlib's Figure.savefig so that, after a chart is saved, its real title and
axis labels are appended to /output/.chart_meta.jsonl. The Reviewer agent (a
text model that cannot see images) uses this to check that every chart has a
meaningful title, labelled axes and units.

It never changes what the script does: savefig runs first and unchanged, and any
problem while recording metadata is ignored so the user's script cannot fail
because of this hook. It is a quality signal, not a security control.
"""
import json
import os

_META = "/output/.chart_meta.jsonl"
_STYLE = "/opt/sandbox/datapilot.mplstyle"


def _install() -> None:
    try:
        import matplotlib.figure as _mf
        import matplotlib.style as _style
    except Exception:  # matplotlib missing/broken: nothing to record
        return
    try:  # house style (visual only - see datapilot.mplstyle); scripts may still override it
        _style.use(_STYLE)
    except Exception:
        pass
    original = _mf.Figure.savefig

    def savefig(self, fname, *args, **kwargs):
        result = original(self, fname, *args, **kwargs)
        try:
            axes = []
            for ax in self.axes:
                has_data = bool(ax.lines or ax.patches or ax.collections or ax.images or ax.containers)
                # Titles live in one of three slots (the house style puts them on the left).
                title = ax.get_title("center") or ax.get_title("left") or ax.get_title("right")
                axes.append({
                    # Text drawn on the axes (bar labels, annotations) - lets the host spot leaked
                    # format strings such as a literal "%,.0f" instead of numbers.
                    "texts": [t.get_text() for t in ax.texts][:40],
                    "title": title,
                    "xlabel": ax.get_xlabel(),
                    "ylabel": ax.get_ylabel(),
                    "has_data": has_data,
                    "legend": ax.get_legend() is not None,
                })
            sup = getattr(self, "_suptitle", None)
            record = {
                "file": os.path.basename(os.fspath(fname)) if isinstance(fname, (str, os.PathLike)) else "",
                "suptitle": sup.get_text() if sup is not None else "",
                "axes": axes,
            }
            with open(_META, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception:  # metadata is best-effort; never break the analysis
            pass
        return result

    _mf.Figure.savefig = savefig


if os.path.isdir("/output"):
    _install()
