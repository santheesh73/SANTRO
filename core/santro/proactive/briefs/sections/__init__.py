"""Brief sections (contract §7): one module per section, each with ``async def build(ctx)``.

``[briefs] sections`` picks them and their order. Each returns ``None`` when its data source
isn't set up or reachable, so a brief never fails because one source is down.
"""
