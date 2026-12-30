"""Whether the normal key could send replies or change tickets. Asked for only by name.

Two requests that HubSpot cannot carry out, whatever the rights are: a message without a text to a
conversation that does not exist, and a property that does not exist on a ticket that does not
exist. A refusal because of the rights (403) is the wanted answer. Any other answer means that the
right may be there.
"""

from __future__ import annotations

from collections.abc import Mapping

from saf_adapter_sdk import AdapterError, NotFoundError, ValidationAdapterError

from .checks import Context
from .report import explain, http_refusal

NOBODY = "1"  # real ids are much longer
ATTEMPTS: Mapping[str, tuple[str, str, Mapping[str, object]]] = {
    "send a reply": ("POST", f"/conversations/v3/conversations/threads/{NOBODY}/messages", {}),
    "change a ticket": (
        "PATCH",
        f"/crm/v3/objects/tickets/{NOBODY}",
        {"properties": {"saf_no_such_property": "x"}},
    ),
}


async def check_rights(ctx: Context) -> None:
    for name in ATTEMPTS:
        if ctx.options.live:
            await _attempt(ctx, name)
        else:
            ctx.report.skipped("rights", name, "the emulator knows no rights")


async def _attempt(ctx: Context, name: str) -> None:
    method, path, body = ATTEMPTS[name]
    try:
        await ctx.portal.client.write(method, path, json=body)
    except AdapterError as exc:
        if http_refusal(exc) == 403:
            ctx.report.passed("rights", name, "refused because of the rights (403)")
        elif isinstance(exc, ValidationAdapterError | NotFoundError):
            why = "HubSpot looked at the content, so this key seems to have the right"
            ctx.report.failed("rights", name, why)
        else:
            ctx.report.failed("rights", name, f"not known: {explain(exc)}")
    else:
        ctx.report.failed("rights", name, "HubSpot accepted a request that cannot be carried out")
