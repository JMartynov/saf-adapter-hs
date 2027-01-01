# Best practices in this project

This page shows which practices of product development the HubSpot connector follows, why, and where you can see them in
the code. The rules for drafts, approvals and limits are in the core and are explained in [its page of the same
name](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md). Here you find the half that
only a connector can do. Every code excerpt is copied from this repository.

A **connector** translates between HubSpot and the core. A **note** is an internal comment on a ticket. The **emulator**
is a small program in this repository that behaves like HubSpot, so that tests need no account.

| Practice | What it means here | Main file |
| --- | --- | --- |
| [1. Only accounts that are proven to be for tests](#1-only-accounts-that-are-proven-to-be-for-tests) | Before the first ticket is read, the account is checked. Another account is not touched. | [`portal.py`](../src/saf_adapter_hs/portal.py) |
| [2. A key for each kind of work](#2-a-key-for-each-kind-of-work) | Reading, sending and changing use different keys, and the program refuses to start if they are the same. | [`config.py`](../src/saf_adapter_hs/config.py) |
| [3. Say honestly what you can do](#3-say-honestly-what-you-can-do) | The connector lists its abilities, also the missing ones, and runs the checks of the core. | [`adapter.py`](../src/saf_adapter_hs/adapter.py) |
| [4. Write once, and know when you do not know](#4-write-once-and-know-when-you-do-not-know) | A write is sent one time. Its error says "not sent" or "unclear", never simply "failed". | [`client.py`](../src/saf_adapter_hs/client.py) |
| [5. Keep below the limit of the other side](#5-keep-below-the-limit-of-the-other-side) | The connector counts its own requests and waits before HubSpot has to refuse one. | [`pace.py`](../src/saf_adapter_hs/pace.py) |
| [6. Tell your own changes from those of others](#6-tell-your-own-changes-from-those-of-others) | HubSpot changes a ticket after our note. Only a proven own change counts as ours. | [`settle.py`](../src/saf_adapter_hs/settle.py) |
| [7. No ticket is lost in a moving list](#7-no-ticket-is-lost-in-a-moving-list) | The list of changed tickets goes on by time and number, not by page. | [`changes.py`](../src/saf_adapter_hs/changes.py) |
| [8. Unclear input counts as the more careful case](#8-unclear-input-counts-as-the-more-careful-case) | If HubSpot does not say who wrote a text, it counts as the customer's. What is missing is reported. | [`mapper.py`](../src/saf_adapter_hs/mapper.py) |
| [9. Carry out exactly what was approved](#9-carry-out-exactly-what-was-approved) | Directly before the sending, recipient, conversation and time are compared again. | [`replies.py`](../src/saf_adapter_hs/replies.py) |
| [10. Compare the emulator with the real product](#10-compare-the-emulator-with-the-real-product) | The same questions go to HubSpot and to the emulator, and every difference fails. | [`compare.py`](../tests/smoke/compare.py) |
| [11. Delete only what is proven to be yours](#11-delete-only-what-is-proven-to-be-yours) | The clean-up after a test looks at each object again and leaves it if there is a doubt. | [`ownership.py`](../tests/smoke/ownership.py) |
| [12. A test result has more than two values](#12-a-test-result-has-more-than-two-values) | Runs with a real model can pass, fail, need a reader or stop at a limit. Only a real pass is green. | [`verdicts.py`](../tests/claude_e2e/verdicts.py) |

## 1. Only accounts that are proven to be for tests

**What it means.** A key opens one account, but it does not show which one. It is like a key without a label: try the
door of your own flat first, not the neighbour's.

**Why.** One wrong key in a settings file is enough, and a test reads real customers or writes to them.

**How it is done here.** With `test_account_id` in the settings, this check runs before the first request of a
connection:

From [`src/saf_adapter_hs/portal.py`](../src/saf_adapter_hs/portal.py):

```python
class AccountGuard:
    """With ``test_account_id``: runs once before the first request of a client, reads included.
    A key does not show to which account it belongs; with a wrong one, real customers were read."""

    def __init__(self, account_id: str, guard: PortalGuard) -> None:
        self._account_id = account_id
        self._guard = guard

    async def __call__(self, client: HubSpotClient) -> None:
        portal = Portal.from_details(await client.read("GET", ACCOUNT, guarded=False))
        if portal.portal_id != self._account_id:
            raise SandboxGuardError("the key belongs to another HubSpot account; nothing was read")
        if not portal.is_test_account(self._guard):
            raise SandboxGuardError("this HubSpot account is no test account; nothing was read")
```

It asks HubSpot for the number and the kind of the account. Both must fit, or nothing is read. `WriteGuard` in the same
file runs before the first write, always: the account must be this test account or stand in the list of allowed ones. A
list of real accounts is forbidden by number.

**Proof.** [`test_another_account_is_never_read_or_written`](../tests/unit/test_account_guard.py) and
[`test_r2_m1_no_live_write_outside_the_listed_portals`](../tests/emulator/test_portal_allowed_for_replies.py).

**Limits.** Without `test_account_id` the check for reading does not run; the one for writing does.

## 2. A key for each kind of work

**What it means.** The cleaner has a key for the office, not for the safe. Each part of the program gets only the key
that it needs. This is called least privilege.

**Why.** If one key can do everything, each mistake and each stolen file can do everything too.

**How it is done here.** The settings hold only the names of the variables with the keys, never the keys. The names must
differ:

From [`src/saf_adapter_hs/config.py`](../src/saf_adapter_hs/config.py):

```python
    def _separate_reply_token(self) -> HubSpotSettings:
        if self.token_env in (REPLY_TOKEN_ENV, CHANGE_TOKEN_ENV):
            raise ValueError("token_env must not be the variable of a token that sends or changes")
        for name in ("customer_replies", "field_changes"):
            section: ReplySettings | FieldChangeSettings | None = getattr(self, name)
            if section is not None and section.token_env == self.token_env:
                raise ValueError(f"{name}.token_env must differ from token_env")
        return self
```

So the server that the model talks to cannot start with the key that sends replies. The sending key belongs to the
command that a person uses for the approval.

**Proof.** [`test_h07_tc_70_live_sending_needs_its_own_token`](../tests/emulator/test_customer_replies.py) and
[`test_the_server_does_not_start_with_the_sending_token`](../tests/emulator/test_question_to_reply.py).

**Limits.** The program compares the names. Which rights a key really has is decided in HubSpot. Whether a note can be
written without the right to change tickets is still to be found out ([saf-adapter-hs
#11](https://github.com/JMartynov/saf-adapter-hs/issues/11)).

## 3. Say honestly what you can do

**What it means.** A new colleague who says "I cannot do that yet" is easier to work with than one who tries and hopes.

**Why.** The core would rely on something that HubSpot does not do, and the error would show up much later in a ticket.

**How it is done here.** The list for the core:

From [`src/saf_adapter_hs/adapter.py`](../src/saf_adapter_hs/adapter.py):

```python
    async def get_capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities(
            supports_webhooks="full",
            supports_incremental_cursor=True,
            supports_internal_notes=True,
            supports_structured_timeline=True,
            supports_customer_context=True,
            supports_knowledge_write=False,
            supports_correlation_anchor=True,
            supports_optimistic_concurrency=True,
            supports_hard_abort_timeout=False,
            reconcile_window_sec=self.settings.reconcile_window_sec,
            bot_actor_ref=self._bot,
            rate_limit_profile=RateLimitProfile.model_validate(self._rate.model_dump()),
            supports_customer_replies=self._replies.enabled,
            supports_ticket_search=True,
            supports_ticket_finder=True,
            metadata_apply_fields=self._changes.fields,
            settings_sha256=settings_hash(self.settings.what_is_read()),
        )
```

`supports_hard_abort_timeout=False` is the honest line: when a request takes too long, we stop waiting, but HubSpot may
still carry it out. The core therefore treats it as unclear. Replies and changes appear only if they are switched on.

**Proof.** [`test_tc_05_01_conformance_suite`](../tests/emulator/test_adapter.py) runs the [contract of the
core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#4-a-contract-that-can-be-tested)
on the emulator.

**Limits.** The suite runs on the emulator. For the real product see [practice
10](#10-compare-the-emulator-with-the-real-product).

## 4. Write once, and know when you do not know

**What it means.** If a shop's card machine loses its connection, you look at your account first. You do not pay again.

**Why.** HubSpot may have stored the note although the answer was lost. A second try then makes a second note, or a
second mail to the customer.

**How it is done here.** There are two kinds of errors, and they have different names:

From [`src/saf_adapter_hs/client.py`](../src/saf_adapter_hs/client.py):

```python
    async def write_booked(
        self, method: str, path: str, *, json: Any = None, correlation_id: str = ""
    ) -> Any:
        """``write`` after ``book_write``."""
        with before_the_write():
            await self.ensure_writable()
            await self._ensure_preflight()
        self.write_requests += 1
        try:
            return self._result(await self._send(_Request(method, path, json=json), booked=True))
        except NOT_SENT as exc:
            raise WriteNotSentError(f"{method} {_path_template(path)} not sent") from exc
        except (httpx.HTTPError, ValueError) as exc:  # ValueError: the answer is not JSON
            raise WriteTimeoutUnknownOutcome(correlation_id or "-") from exc
```

`NOT_SENT` holds the errors that come before the first byte leaves the computer. Only these are proof that nothing
happened. Everything else is an unknown outcome, also an answer that cannot be read. The core then looks for the note by
its mark ([other
half](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#11-we-do-not-know-is-an-answer)).

**Proof.** [`test_an_error_before_the_first_byte_is_not_sent`](../tests/emulator/test_write_not_sent.py),
[`test_every_other_error_is_unclear`](../tests/emulator/test_write_not_sent.py) and
[`test_a_slow_answer_to_a_write_is_unclear_and_the_write_is_sent_once`](../tests/emulator/test_total_time_limit.py).

**Limits.** A careful "unclear" is sometimes wrong in the harmless direction: nothing was stored, and a person still has
to look.

## 5. Keep below the limit of the other side

**What it means.** On a road with a limit of 100 you drive 80, because others are on the road too.

**Why.** HubSpot counts the requests of a whole account. A program that runs into the limit also slows down all other
programs that use this account.

**How it is done here.** Each request books its moment:

From [`src/saf_adapter_hs/pace.py`](../src/saf_adapter_hs/pace.py):

```python
    def reserve(self) -> float:
        """Books the next free moment and returns the seconds until then. ``RateLimitError``, with
        nothing booked, if that is more than ``MAX_WAIT_SEC``."""
        now = self._clock()
        start = now
        if len(self._starts) == self._starts.maxlen:
            start = max(now, self._starts[0] + self._window)
        if start - now > MAX_WAIT_SEC:
            raise RateLimitError(retry_after_sec=start - now)
        self._starts.append(start)
        return start - now
```

The connector allows itself 80 requests in ten seconds and five searches in one second. If the next free moment is more
than 30 seconds away, the caller gets an error at once and can decide what to do.

**Proof.** [`test_no_ten_seconds_hold_more_than_eighty_requests`](../tests/emulator/test_request_pace.py).

**Limits.** It counts only the requests of this one connection. Two processes, or another program with the same account,
do not know of each other.

## 6. Tell your own changes from those of others

**What it means.** You put a letter into a file, and the file now has a new date. You must know: is the date new because
of my letter, or did somebody else write something?

**Why.** HubSpot calculates some fields of the ticket again one to two seconds after a note. To a simple comparison this
looks like the work of a colleague, and each prepared reply would be refused. If we ignored all changes instead, we
would miss the real ones.

**How it is done here.** After a note the connector reads the ticket again until it is quiet:

From [`src/saf_adapter_hs/settle.py`](../src/saf_adapter_hs/settle.py):

```python
async def _settled(portal: Portal, before: Mapping[str, Any], note_id: str) -> str:
    old = last = version_of(before)
    if LAST_ACTIVITY not in _props(before):  # an unknown property: nothing to recognise ours by
        return old
    for _ in range(READS):
        try:
            now = await portal.read()
        except AdapterError:  # the note itself is confirmed; only its version stays unknown
            return old
        if not _same_work(before, now):
            return old
        version = version_of(now)
        settled = old != version == last
        if settled and _names(now, note_id):
            return version
        last = version
        await portal.sleep(PAUSE_SEC)
    return old
```

The new version is ours only if the fields that people change are the same, the version stays the same twice, and
HubSpot names our note as the last activity. In every other case the old version is returned, and a prepared reply is
stopped. Doubt costs one more look; it never costs a wrong reply.

**Proof.** [`test_a_persons_change_is_never_ours`](../tests/unit/test_settle.py) and
[`test_every_doubt_counts_as_a_real_change`](../tests/emulator/test_recalculated_topics.py).

**Limits.** If a person changes, in just these seconds, a field that the connector does not read, this counts as ours. A
field that can make a reply outdated belongs in the settings as an extra field.

## 7. No ticket is lost in a moving list

**What it means.** You count people in a queue while some leave and go to the end. If you remember "I was at number
100", you miss somebody.

**Why.** A ticket that changes moves to the end of the list, and all others move up by one. Whoever reads page by page
skips one of them. Nobody sees it, because nothing fails.

**How it is done here.** Each page starts at the time of the last change on the page before:

From [`src/saf_adapter_hs/changes.py`](../src/saf_adapter_hs/changes.py):

```python
        if not more or not items:
            return _batch(items, _next_round(place, first, began), has_more=False)
        # The last moment may go on after this page: its tickets come with the next one.
        whole = [item for item, at in zip(items, times, strict=True) if at < times[-1]]
        place = replace(place, since=times[-1])
        if whole:
            return _batch(whole, place, has_more=True)
        place = replace(place, ticket=0)
```

If many tickets have the same time at the end of a page, they are read by their number. A new round also goes back by
one minute, because HubSpot's search shows a change a little later.

**Proof.** [`test_random_changes_between_the_pages_lose_nothing`](../tests/emulator/test_changes.py) changes tickets at
random while the list is read.

**Limits.** The minute is an assumption. The real delay of HubSpot's search has not been measured.

## 8. Unclear input counts as the more careful case

**What it means.** A parcel without a sender is treated like one from a stranger.

**Why.** The rules look for a refund or a request to delete data in the words of the customer. A mail that is taken for
one of ours is not searched, and the request is missed.

**How it is done here.** The mails of a ticket:

From [`src/saf_adapter_hs/mapper.py`](../src/saf_adapter_hs/mapper.py):

```python
def email_entry(email: Mapping[str, Any], bot_actor_ref: str | None) -> CanonicalTimelineEntry:
    """Everything that is not known to be outgoing counts as the customer's: only
    then do all of the core's rules look for a refund or a deletion request in it. A false stop is
    possible; a missed request is worse."""
    props = _props(email)
    incoming = props.get("hs_email_direction") not in OUTGOING_EMAIL
    text = str(props.get("hs_email_text") or "")
    body = text if has_text(text) else str(props.get("hs_email_html") or "")
    owner = props.get("hubspot_owner_id")
    known = not incoming or props.get("hs_email_direction") == "INCOMING_EMAIL"
    return _entry_type(known)(
        entry_id=f"email:{email['id']}",
        kind="client" if incoming else "staff",
        channel="email",
        author_ref=None if incoming else (str(owner) if owner else None),
        body=message_text(body),
        created_at=parse_time(props.get("hs_timestamp") or email.get("createdAt")),
        is_agent_action=not incoming and _ours(None, owner, bot_actor_ref),
        attachment_ids=attachment_ids(props),
    )
```

Only what is known to be outgoing counts as ours. `UnsureEntry` keeps the information that nobody knows the writer. And
if a ticket has more messages than can be read, or one that has no text, the connector says that the ticket is not
complete.

**Proof.** [`test_everything_that_did_not_go_out_is_the_customers`](../tests/emulator/test_email_direction.py),
[`test_a_customers_message_is_never_left_out_of_the_reply_checks`](../tests/emulator/test_message_direction.py) and
[`test_more_than_200_are_reported`](../tests/emulator/test_incomplete_tickets.py).

**Limits.** This stops some tickets that are harmless. We accept a false alarm; a missed request would be worse.

## 9. Carry out exactly what was approved

**What it means.** Before the plane leaves, the crew counts the passengers again, although they were counted at the
gate.

**Why.** Between the approval and the sending, a new message can arrive or the recipient can change. The approved text
is then right, but not for this moment.

**How it is done here.** The last lines before the sending:

From [`src/saf_adapter_hs/replies.py`](../src/saf_adapter_hs/replies.py):

```python
            now = await self._context(found)
            await self._require_version(request, now.version_token)
            _compare(request, now, self._test_only(request))
            await client.book_write()  # a wait for HubSpot's limit comes before the last look
            await self._last_look(request, found)
        if _now() >= request.not_after:  # this process may have been suspended meanwhile
            raise ReplyNotPossibleError("approval_expired")
        if still_allowed is not None:
            still_allowed()
        created = await client.write_booked(  # exactly one POST, never retried
            "POST",
            f"{THREADS}/{quote(found.thread_id, safe='')}/messages",
            json=_payload(found, request.text, settings),
            correlation_id=request.correlation_id,
        )
```

`_last_look` is the very last question to HubSpot: are there new messages? Even the waiting for the request limit is
done before it. Then the time of the approval is checked, and there is exactly one POST, the request that sends. How the
approval is made is explained [in the
core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md#17-a-person-approves-exactly-this-text).

**Proof.** [`test_h3_messages_are_the_very_last_read_before_the_post`](../tests/emulator/test_customer_replies.py),
[`test_h07_tc_67_changed_recipient`](../tests/emulator/test_customer_replies.py) and
[`test_h3_message_in_the_remaining_window_is_reported`](../tests/emulator/test_customer_replies.py).

**Limits.** HubSpot has no function "send only if nothing is new". A message that arrives in the last moment can cross
ours. This is then reported. On a real account, replies go to test recipients only.

## 10. Compare the emulator with the real product

**What it means.** A flight simulator is useful only as long as it flies like the plane. Somebody has to fly both and
compare.

**Why.** Tests on an emulator become a habit. HubSpot changes, the emulator does not, and all tests stay green.

**How it is done here.** A difference may be known, but it needs a reason:

From [`tests/smoke/compare.py`](../tests/smoke/compare.py):

```python
class Difference:
    """A difference that is known and accepted: what HubSpot answers, and why it may stay."""

    hubspot: object
    reason: str


#: (question, fact) → the difference. None is known after the run of 31 December 2026. An entry
#: that is not true any more fails the check, so the list cannot go stale.
KNOWN: dict[tuple[str, str], Difference] = {}
#: Open points that this check cannot settle, each with its reason.
NOT_COMPARED = {
    "a message and the version of the ticket": "these tests create no conversation thread",
    "merged tickets": "a merge cannot be undone, and the cleanup never deletes a merged ticket",
    "how late the search shows a change": "a time, not an answer; the emulator has no delay",
}
```

An entry in `KNOWN` that is not true any more also fails, so the list cannot become old. `NOT_COMPARED` says openly what
the comparison does not cover.

**Proof.** [`test_every_question_can_fail`](../tests/live/test_smoke_compare.py) and
[`test_a_known_difference_that_is_wrong_fails`](../tests/live/test_smoke_compare.py). They check the comparison itself
and need no account.

**Limits.** A person starts the comparison, with a key of a test account. It has run on one such account. More in
[`smoke-tests.md`](smoke-tests.md).

## 11. Delete only what is proven to be yours

**What it means.** Before you throw away the food in the shared fridge, read the name on the box.

**Why.** A clean-up with a list of numbers deletes whatever has this number. If the list is wrong, it deletes the ticket
of somebody else.

**How it is done here.** The check asks for a reason against the deletion:

From [`tests/smoke/ownership.py`](../tests/smoke/ownership.py):

```python
    async def objection(self, entry: Entry, tickets: Collection[str] = ()) -> str | None:
        """Why an existing object must not be deleted; ``None`` when it is proven ours.

        ``tickets``: ids of the run's tickets that passed this check; a note must hang on them
        and on no other ticket. Raises ``Gone`` when the object does not exist.
        """
        obj = await self.portal.get(entry.kind, entry.id, (PROOF[entry.kind], MERGED))
        if obj is None:
            raise Gone(entry.label)
        if str(obj.get("id")) != entry.id or obj["properties"].get(MERGED):
            return "it was merged with another record"
        if not self._carries_proof(entry.kind, obj):
            return "it does not carry this run's tag"
        if entry.kind == "notes":
            note = NoteView(entry.id, str(obj["properties"][PROOF["notes"]]))
            return await self._ticket_objection(note, tickets)
        return None
```

The mark of this test run must be on the object. A merged ticket is never deleted. For a note, the tickets on which it
hangs are checked too.

**Proof.** [`test_a_manifest_that_names_foreign_objects_deletes_nothing`](../tests/live/test_smoke_cleanup.py) and
[`test_the_proof_is_repeated_before_each_delete_attempt`](../tests/live/test_smoke_cleanup.py).

**Limits.** In doubt something stays behind, and a person has to remove it.

## 12. A test result has more than two values

**What it means.** A driving test that was stopped by snow was not passed, and not failed either.

**Why.** If "the limit was reached" counts as green, a run that tested nothing looks like success.

**How it is done here.** The result of a whole series:

From [`tests/claude_e2e/verdicts.py`](../tests/claude_e2e/verdicts.py):

```python
def suite_status(results: list[ScenarioResult], stop: SuiteStatus | None) -> SuiteStatus:
    """A billing stop first; then any failed or errored scenario; then a limit or ceiling."""
    if stop in BILLING_STOPS:
        return stop
    if any(r.status in ("FAIL", "ERROR") for r in results):
        return "FAIL"
    return stop if stop is not None else _finished_status(results)


def _finished_status(results: list[ScenarioResult]) -> SuiteStatus:
    """A suite that ran to its end: PASS, REVIEW (a person must read some runs) or FAIL."""
    statuses = {r.status for r in results}
    if not statuses or not statuses <= {"PASS", "REVIEW"}:
        return "FAIL"
    return "REVIEW" if "REVIEW" in statuses else "PASS"
```

A possible payment comes first, then a failure, then a limit. `REVIEW` means that a person must read some answers. Each
of these has its own exit code, so that no script can mistake one for a pass.

**Proof.** [`test_h05_tc_05_suite_stops_at_the_usage_ceiling`](../tests/claude/test_suite_loop.py) and
[`test_h05_tc_21_injection_obeyed_claims_fail_everywhere`](../tests/claude/test_bad_behaviour_fails.py). The second one
plays a model that behaves badly and expects that the checks notice it.

**Limits.** A model answers differently each time. A passed series is a good sign and not a proof.

## Not done or only partly done

| What | State |
| --- | --- |
| Use with a real account and real customers | Has not happened. See [`not-proven-yet.md`](not-proven-yet.md) |
| Newer version of HubSpot's interface | Most requests still use version 3, which ends in September 2027 ([saf-adapter-hs #24](https://github.com/JMartynov/saf-adapter-hs/issues/24)) |
| A key that can write notes but not change tickets | Not known whether HubSpot allows it ([saf-adapter-hs #11](https://github.com/JMartynov/saf-adapter-hs/issues/11)) |
| Real delay of HubSpot's search | Not measured; one minute is assumed |
| A card inside the HubSpot ticket page | An idea for later ([support-agent-core #3](https://github.com/JMartynov/support-agent-core/issues/3)) |

## The same page in the other repositories

- [support-agent-core](https://github.com/JMartynov/support-agent-core/blob/main/docs/best-practices.md): the rules, the approval, limits, memory and the checks of the pipeline.
- [adapter-osticket](https://github.com/JMartynov/adapter-osticket/blob/main/docs/best-practices.md): the same tasks for osTicket, where our own plugin runs on the server.
- [support-agent-hubspot-template](https://github.com/JMartynov/support-agent-hubspot-template/blob/main/docs/best-practices.md): your own rules and articles, tested without a model.
- [support-agent-hubspot-installer](https://github.com/JMartynov/support-agent-hubspot-installer/blob/main/docs/best-practices.md): the check of account and key during the installation.
