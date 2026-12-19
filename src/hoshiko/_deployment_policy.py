"""Validate server-wide ownership before a candidate deployment is activated."""
from ._routing import default_host


def _overlap(a,b):
    a=a.lower().rstrip('.'); b=b.lower().rstrip('.')
    if a==b: return True
    if a=='*' or b=='*': return False  # A single catch-all is only the final fallback.
    if a.startswith('*.') and b.startswith('*.'):
        return a[1:].endswith(b[1:]) or b[1:].endswith(a[1:])
    if a.startswith('*.'): return b.endswith(a[1:])
    if b.startswith('*.'): return a.endswith(b[1:])
    return False


def validate_deployment_ownership(sup,manifest):
    routes=set(manifest.routes)|{default_host(manifest.name,sup.opts.base_domain)}
    for dep in sup.apps.values():
        other=dep.manifest
        if other.name==manifest.name or other.name=='hoshiko-console': continue
        claims=set(other.routes)|{default_host(other.name,sup.opts.base_domain)}
        if any(_overlap(a,b) for a in routes for b in claims):
            raise ValueError(f'route conflicts with application {other.name}; detach or transfer its claim first')
        def queue_identity(m, queue):
            if not hasattr(sup,'catalog'): return queue
            try:
                return sup.catalog.resolve(m.name,'queue',queue,'')['storage_key']
            except ValueError: return queue
        duplicate={queue_identity(manifest,q) for q in manifest.queue_consumers}&{queue_identity(other,q) for q in other.queue_consumers}
        if duplicate:
            raise ValueError(f'queue {sorted(duplicate)[0]} already has consumer application {other.name}')
