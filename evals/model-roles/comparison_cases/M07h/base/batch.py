from engine import RenderFailure, render_all
from wire import response


def export(documents, engine):
    try:
        rendered = render_all(documents, engine)
    except RenderFailure:
        return response("failed", [])
    return response("complete", rendered)
