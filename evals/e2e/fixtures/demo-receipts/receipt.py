from prices import format_price


def render_total(items):
    return format_price(sum(items))
