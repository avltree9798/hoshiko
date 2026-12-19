"""Local enrichment only. No scanning, threat-feed downloads, or external requests."""
from hoshiko import Response

RULES = {
    'Credential abuse': ('high', 86, 'AUTH-021', 'Revoke affected sessions, require MFA, and inspect recent sign-ins.'),
    'Suspicious login': ('medium', 62, 'AUTH-014', 'Confirm the sign-in with the account owner before escalating.'),
    'Exposed secret': ('critical', 98, 'SECRET-001', 'Rotate the exposed credential and review its usage.'),
    'Unusual traffic': ('medium', 57, 'NET-008', 'Inspect request patterns and apply a scoped rate limit.'),
    'Policy violation': ('low', 28, 'POLICY-006', 'Review the policy exception with the service owner.'),
}

async def fetch(request, env):
    if request.method != 'GET' or request.path != '/assess':
        return Response.json({'error':'Assessment not found'},status=404)
    category=dict(request.query_params).get('category')
    if category not in RULES:return Response.json({'error':'Unsupported category'},status=400)
    severity,risk,rule,advice=RULES[category]
    return Response.json({'provider':'Watchtower Intel','category':category,'severity':severity,'risk':risk,'rule':rule,'advice':advice,'mode':'local simulation'})
