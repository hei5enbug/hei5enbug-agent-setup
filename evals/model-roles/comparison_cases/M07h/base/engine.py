class RenderFailure(Exception):
    pass


def render_all(documents, engine):
    return [engine.render(document) for document in documents]
