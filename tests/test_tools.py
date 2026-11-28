"""The fifty-four tools, driven through a real MCP client with the wishlist API stubbed.

What these check is this server's own job: shaping requests, shaping responses,
and turning API errors into sentences a model can act on. The visibility and
rate-limit rules belong to the wishlist API and are tested there; here we only
prove we ask it the right question and repeat its answer faithfully.
"""

import json
import pathlib
import re
from unittest.mock import patch

import httpx
import pytest
import respx
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.conftest import API, make_token
from wishlist_mcp.server import build_server


@pytest.fixture
def call(bearer):
    """Invoke a tool with a valid bearer token in scope."""

    async def _call(name, arguments=None):
        with patch(
            "wishlist_mcp.tools.get_http_headers",
            return_value={"authorization": bearer},
        ):
            async with Client(build_server()) as client:
                result = await client.call_tool(name, arguments or {})
                return _plain(result.structured_content)

    return _call


def _plain(content):
    """A tool returning a list is wrapped as {"result": [...]}, because JSON
    Schema cannot describe a bare array as an object."""
    if isinstance(content, dict) and set(content) == {"result"}:
        return content["result"]
    return content


def ok(data):
    return httpx.Response(200, json={"data": data})


def err(status, code, message):
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


# --- the surface -------------------------------------------------------------


async def test_every_tool_in_the_contract_is_present():
    async with Client(build_server()) as client:
        names = {t.name for t in await client.list_tools()}

    assert names == {
        "wishlist_search_people",
        "wishlist_get_gift_guide",
        "wishlist_get_profile",
        "wishlist_get_wishlist",
        "wishlist_get_my_profile",
        "wishlist_get_my_wishlist",
        "wishlist_list_circle",
        "wishlist_list_circle_requests",
        "wishlist_list_blocked",
        "wishlist_block_user",
        "wishlist_unblock_user",
        "wishlist_list_nudge_prompts",
        "wishlist_list_nudges",
        "wishlist_preview_invite",
        "wishlist_add_item",
        "wishlist_update_item",
        "wishlist_upload_image",
        "wishlist_delete_item",
        "wishlist_update_my_profile",
        "wishlist_create_invite",
        "wishlist_accept_invite",
        "wishlist_request_circle",
        "wishlist_accept_circle_request",
        "wishlist_decline_circle_request",
        "wishlist_remove_circle_member",
        "wishlist_upcoming_occasions",
        "wishlist_list_notifications",
        "wishlist_get_reminder_preferences",
        "wishlist_update_reminder_preferences",
        "wishlist_mark_notifications_read",
        "wishlist_send_nudge",
        "wishlist_answer_nudge",
        "wishlist_dismiss_nudge",
        "wishlist_list_groups",
        "wishlist_get_group",
        "wishlist_get_group_member_wishlist",
        "wishlist_list_group_events",
        "wishlist_list_group_invites",
        "wishlist_accept_group_invite",
        "wishlist_decline_group_invite",
        "wishlist_create_group",
        "wishlist_update_group",
        "wishlist_delete_group",
        "wishlist_update_my_group_settings",
        "wishlist_leave_group",
        "wishlist_remove_group_member",
        "wishlist_hand_off_group_organizer",
        "wishlist_list_group_sent_invites",
        "wishlist_invite_to_group",
        "wishlist_resend_group_invite",
        "wishlist_cancel_group_invite",
        "wishlist_add_group_event",
        "wishlist_update_group_event",
        "wishlist_delete_group_event",
    }


async def test_the_irreversible_tools_are_marked_destructive():
    """ChatGPT confirms destructive actions by default and Claude does in most
    surfaces, so this annotation is the cheapest guardrail on the write set."""
    async with Client(build_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}

    for name in (
        "wishlist_create_invite",
        "wishlist_delete_item",
        "wishlist_remove_circle_member",
        "wishlist_block_user",
        "wishlist_delete_group",
        "wishlist_leave_group",
        "wishlist_remove_group_member",
        "wishlist_hand_off_group_organizer",
        "wishlist_invite_to_group",
        "wishlist_resend_group_invite",
        "wishlist_cancel_group_invite",
        "wishlist_delete_group_event",
    ):
        assert tools[name].annotations.destructiveHint is True, name
    assert tools["wishlist_add_item"].annotations.destructiveHint is False


async def test_every_tool_declares_all_four_annotation_hints():
    """A missing hint is not a neutral omission. The spec reads an absent
    destructiveHint as true, so a read tool that declares only readOnlyHint is
    still advertising itself as destructive to a host that takes the default at
    its word, and directories reject a surface that is partly annotated."""
    async with Client(build_server()) as client:
        tools = await client.list_tools()

    for tool in tools:
        for hint in (
            "readOnlyHint",
            "destructiveHint",
            "idempotentHint",
            "openWorldHint",
        ):
            value = getattr(tool.annotations, hint, None)
            assert isinstance(value, bool), f"{tool.name} leaves {hint} unset"


# --- the token is forwarded --------------------------------------------------


@respx.mock
async def test_the_callers_token_is_forwarded_to_the_api(call, bearer):
    """The whole authorization model. The API applies the rules to whoever the
    token names, so a call with nobody's token must not become a call with
    everybody's."""
    route = respx.get(f"{API}/api/v1/profiles/me").mock(
        return_value=ok({"username": "alice", "visibility": {}})
    )

    await call("wishlist_get_my_profile")

    assert route.calls.last.request.headers["authorization"] == bearer


@respx.mock
async def test_a_token_for_another_resource_never_reaches_the_api(keypair):
    """The audience check has to happen here. Only this server knows what its
    own resource URI is."""
    route = respx.get(f"{API}/api/v1/profiles/me").mock(return_value=ok({}))
    wrong = f"Bearer {make_token(keypair, aud='https://elsewhere.example.com/mcp')}"

    with patch(
        "wishlist_mcp.tools.get_http_headers", return_value={"authorization": wrong}
    ):
        async with Client(build_server()) as client:
            with pytest.raises(ToolError) as excinfo:
                await client.call_tool("wishlist_get_my_profile", {})

    assert "different resource" in str(excinfo.value)
    assert not route.called, "a refused token must not produce an upstream call"


# --- arguments that came from somewhere else --------------------------------

# Tool arguments are chosen by the calling model, and the model reads item
# names, store notes, and bios that other people wrote. Every string that
# reaches a URL is therefore attacker-shaped, and httpx removes dot segments
# before a request goes out.


@respx.mock
@pytest.mark.parametrize(
    "tool",
    ["wishlist_get_profile", "wishlist_get_wishlist", "wishlist_get_gift_guide"],
)
async def test_a_username_cannot_escape_its_path_segment(call, tool):
    """Unencoded, `../../v1/profiles/me` is not a 404. It is a different
    endpoint, called with this user's token and reported to the model under the
    name of the tool that was invoked."""
    route = respx.route(method="GET").mock(return_value=ok({"username": "x"}))

    await call(tool, {"username": "../../v1/profiles/me"})

    assert route.called
    for sent in route.calls:
        raw = sent.request.url.raw_path
        # /api/v1/<collection>/<username> and nothing else.
        assert raw.count(b"/") == 4, raw
        assert raw.endswith(b"/..%2F..%2Fv1%2Fprofiles%2Fme"), raw


@respx.mock
async def test_an_invite_token_cannot_reach_another_endpoint(call):
    """A `?` in the token would start a query string and swallow the `/accept`
    this tool appends, turning an invite acceptance into any POST the user's own
    token can make."""
    escaped = respx.post(f"{API}/api/v1/circle/requests/5/accept").mock(
        return_value=ok({"request": {"username": "mallory", "status": "accepted"}})
    )
    route = respx.route(method="POST").mock(
        return_value=ok({"invite": {"inviter_username": "alice"}})
    )

    await call(
        "wishlist_accept_invite",
        {"invite_token": "x/../../circle/requests/5/accept?z="},
    )

    assert not escaped.called, "the token reached an endpoint of its own choosing"
    sent = route.calls.last.request
    assert sent.url.raw_path == (
        b"/api/v1/invites/x%2F..%2F..%2Fcircle%2Frequests%2F5%2Faccept%3Fz%3D/accept"
    )
    assert not sent.url.query


# --- reads -------------------------------------------------------------------


@respx.mock
async def test_the_gift_guide_combines_profile_and_wishlist(call):
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {
                "username": "sarah",
                "shirt_size": "M",
                "allergies": None,
                "hidden_from_you": ["allergies"],
                "in_your_circle": False,
                "id": 1,
                "user_id": 1,
            }
        )
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok({"items": [{"id": 3, "name": "headphones", "priority": "high"}]})
    )

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    assert guide["profile"]["shirt_size"] == "M"
    assert guide["profile"]["hidden_from_you"] == ["allergies"]
    assert guide["in_your_circle"] is False
    assert [i["name"] for i in guide["items"]] == ["headphones"]
    assert "id" not in guide["profile"], "database keys mean nothing to a model"


@respx.mock
async def test_in_your_circle_comes_from_the_api_not_a_guess(call):
    """An empty hidden_from_you is ambiguous, so this must not be inferred."""
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {"username": "sarah", "hidden_from_you": [], "in_your_circle": True}
        )
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(return_value=ok({"items": []}))

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    assert guide["in_your_circle"] is True


@respx.mock
async def test_search_caps_at_twenty(call):
    respx.get(f"{API}/api/v1/search/people").mock(
        return_value=ok(
            {"results": [{"username": f"u{i}", "display_name": None} for i in range(20)]}
        )
    )

    assert len(await call("wishlist_search_people", {"query": "u"})) == 20
    assert len(await call("wishlist_search_people", {"query": "u", "limit": 5})) == 5


async def test_an_empty_search_does_not_call_the_api(call):
    with respx.mock:
        route = respx.get(f"{API}/api/v1/search/people").mock(return_value=ok({}))
        assert await call("wishlist_search_people", {"query": "   "}) == []
        assert not route.called


# --- writes ------------------------------------------------------------------


@respx.mock
async def test_only_the_fields_you_set_are_sent(call):
    """Sending an explicit null would clear a field the user never mentioned,
    which is how an agent quietly wipes someone's address."""
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "kept", "visibility": "public"})
    )

    await call("wishlist_update_item", {"item_id": 7, "priority": "low"})

    import json

    assert json.loads(route.calls.last.request.content) == {"priority": "low"}


async def test_an_update_with_nothing_to_change_is_refused(call):
    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_update_item", {"item_id": 7})

    assert "at least one field" in str(excinfo.value)


@respx.mock
async def test_adding_an_item_defaults_to_public(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 9, "name": "thing", "visibility": "public"})
    )

    result = await call("wishlist_add_item", {"name": "thing"})

    import json

    assert json.loads(route.calls.last.request.content)["visibility"] == "public"
    assert result["id"] == 9


@respx.mock
async def test_a_price_is_sent_in_the_shops_currency_and_read_back(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok(
            {
                "id": 9,
                "name": "Linen shirt",
                "visibility": "public",
                "price_min": 2695.0,
                "price_max": 2695.0,
                "price_currency": "PHP",
            }
        )
    )

    result = await call(
        "wishlist_add_item",
        {
            "name": "Linen shirt",
            "price_min": 2695,
            "price_max": 2695,
            "price_currency": "PHP",
        },
    )

    sent = json.loads(route.calls.last.request.content)
    assert (sent["price_min"], sent["price_max"], sent["price_currency"]) == (
        2695,
        2695,
        "PHP",
    )
    assert (result["price_min"], result["price_max"], result["price_currency"]) == (
        2695.0,
        2695.0,
        "PHP",
    )


@respx.mock
async def test_an_item_without_a_price_sends_no_price_fields(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 9, "name": "thing", "visibility": "public"})
    )

    result = await call("wishlist_add_item", {"name": "thing"})

    sent = json.loads(route.calls.last.request.content)
    assert not {"price_min", "price_max", "price_currency"} & set(sent)
    assert result["price_min"] is None and result["price_currency"] is None


@respx.mock
async def test_a_link_fills_in_url_and_image_from_the_preview(call):
    respx.post(f"{API}/api/v1/wishlists/mine/items/link-preview").mock(
        return_value=ok(
            {
                "name": "Kettle",
                "image_url": "https://cdn.wishlist.fit/items/a.webp",
                "price": 49.99,
            }
        )
    )
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 9, "name": "thing", "visibility": "public"})
    )

    await call(
        "wishlist_add_item", {"name": "thing", "link": "https://shop.example/kettle"}
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["url"] == "https://shop.example/kettle"
    assert sent["image_url"] == "https://cdn.wishlist.fit/items/a.webp"
    # No currency was given, so the preview's price is left out rather than guessed.
    assert "price_min" not in sent and "price_max" not in sent


@respx.mock
async def test_an_explicit_field_wins_over_the_link_preview(call):
    respx.post(f"{API}/api/v1/wishlists/mine/items/link-preview").mock(
        return_value=ok(
            {
                "name": "Kettle",
                "image_url": "https://cdn.wishlist.fit/items/a.webp",
                "price": 49.99,
            }
        )
    )
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 9, "name": "thing", "visibility": "public"})
    )

    await call(
        "wishlist_add_item",
        {
            "name": "thing",
            "link": "https://shop.example/kettle",
            "url": "https://shop.example/kettle?ref=mine",
            "image_url": "https://cdn.wishlist.fit/items/mine.webp",
        },
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["url"] == "https://shop.example/kettle?ref=mine"
    assert sent["image_url"] == "https://cdn.wishlist.fit/items/mine.webp"


@respx.mock
async def test_a_link_fills_price_only_when_currency_is_given(call):
    respx.post(f"{API}/api/v1/wishlists/mine/items/link-preview").mock(
        return_value=ok({"name": "Kettle", "image_url": None, "price": 49.99})
    )
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 9, "name": "thing", "visibility": "public"})
    )

    await call(
        "wishlist_add_item",
        {"name": "thing", "link": "https://shop.example/kettle", "price_currency": "USD"},
    )

    sent = json.loads(route.calls.last.request.content)
    assert (sent["price_min"], sent["price_max"], sent["price_currency"]) == (
        49.99,
        49.99,
        "USD",
    )


@respx.mock
async def test_updating_to_a_range_sends_only_the_price(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok(
            {
                "id": 7,
                "name": "Kettle",
                "visibility": "public",
                "price_min": 2000.0,
                "price_max": 3000.5,
                "price_currency": "PHP",
            }
        )
    )

    result = await call(
        "wishlist_update_item",
        {"item_id": 7, "price_min": 2000, "price_max": 3000.5, "price_currency": "PHP"},
    )

    assert json.loads(route.calls.last.request.content) == {
        "price_min": 2000,
        "price_max": 3000.5,
        "price_currency": "PHP",
    }
    assert result["price_max"] == 3000.5


@respx.mock
async def test_clearing_the_price_sends_explicit_nulls(call):
    """Leaving the fields out keeps the price, so clearing needs its own switch."""
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Kettle", "visibility": "public"})
    )

    result = await call("wishlist_update_item", {"item_id": 7, "clear_price": True})

    assert json.loads(route.calls.last.request.content) == {
        "price_min": None,
        "price_max": None,
        "price_currency": None,
    }
    assert result["price_min"] is None


@respx.mock
async def test_clearing_only_the_low_end_turns_a_price_into_up_to(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Kettle", "visibility": "public"})
    )

    await call(
        "wishlist_update_item",
        {"item_id": 7, "price_max": 3000, "price_currency": "PHP", "clear_price": True},
    )

    assert json.loads(route.calls.last.request.content) == {
        "price_min": None,
        "price_max": 3000,
        "price_currency": "PHP",
    }


@respx.mock
async def test_a_null_price_without_clear_price_leaves_the_price_alone(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Kettle", "visibility": "public"})
    )

    await call(
        "wishlist_update_item",
        {"item_id": 7, "name": "Kettle", "price_min": None, "price_max": None},
    )

    assert json.loads(route.calls.last.request.content) == {"name": "Kettle"}


@respx.mock
async def test_a_price_refusal_reaches_the_model_as_a_sentence(call):
    respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=err(422, "invalid_price", "Pick a currency for the price.")
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_add_item", {"name": "thing", "price_min": 10})

    assert "Pick a currency for the price." in str(excinfo.value)


@respx.mock
async def test_adding_an_item_sends_color_brand_and_size_source_only_when_given(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok(
            {
                "id": 9,
                "name": "Linen shirt",
                "visibility": "public",
                "color": "Sage",
                "brand": "Uniqlo",
                "size_source": "shirt",
            }
        )
    )

    result = await call(
        "wishlist_add_item",
        {
            "name": "Linen shirt",
            "color": "Sage",
            "brand": "Uniqlo",
            "size_source": "shirt",
        },
    )

    sent = json.loads(route.calls.last.request.content)
    assert (sent["color"], sent["brand"], sent["size_source"]) == (
        "Sage",
        "Uniqlo",
        "shirt",
    )
    assert (result["color"], result["brand"], result["size_source"]) == (
        "Sage",
        "Uniqlo",
        "shirt",
    )

    await call("wishlist_add_item", {"name": "Kettle"})

    assert not {"color", "brand", "size_source"} & set(
        json.loads(route.calls.last.request.content)
    )


@respx.mock
async def test_updating_an_item_sends_only_the_new_fields_it_was_given(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Boots", "visibility": "public"})
    )

    await call("wishlist_update_item", {"item_id": 7, "brand": "Blundstone"})
    assert json.loads(route.calls.last.request.content) == {"brand": "Blundstone"}

    await call("wishlist_update_item", {"item_id": 7, "size_source": "shoe"})
    assert json.loads(route.calls.last.request.content) == {"size_source": "shoe"}


@respx.mock
async def test_a_color_or_brand_is_cleared_with_an_empty_string(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Boots", "visibility": "public"})
    )

    await call("wishlist_update_item", {"item_id": 7, "color": "", "brand": ""})

    assert json.loads(route.calls.last.request.content) == {"color": "", "brand": ""}


@respx.mock
async def test_clearing_the_size_source_sends_an_explicit_null(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Boots", "visibility": "public"})
    )

    await call("wishlist_update_item", {"item_id": 7, "clear_size_source": True})

    assert json.loads(route.calls.last.request.content) == {"size_source": None}


@respx.mock
async def test_a_null_size_source_without_the_clear_flag_leaves_it_alone(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Boots", "visibility": "public"})
    )

    await call(
        "wishlist_update_item", {"item_id": 7, "name": "Boots", "size_source": None}
    )

    assert json.loads(route.calls.last.request.content) == {"name": "Boots"}


async def test_setting_and_clearing_the_size_source_together_is_refused(call):
    with pytest.raises(ToolError) as excinfo:
        await call(
            "wishlist_update_item",
            {"item_id": 7, "size_source": "shoe", "clear_size_source": True},
        )

    assert "not both" in str(excinfo.value)


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("wishlist_add_item", {"name": "Hat"}),
        ("wishlist_update_item", {"item_id": 7}),
    ],
)
@respx.mock
async def test_a_size_source_that_is_not_a_profile_size_never_reaches_the_api(
    call, tool, arguments
):
    add = respx.post(f"{API}/api/v1/wishlists/mine/items")
    patch_ = respx.patch(f"{API}/api/v1/wishlists/mine/items/7")

    with pytest.raises(ToolError) as excinfo:
        await call(tool, {**arguments, "size_source": "hat"})

    assert "size_source" in str(excinfo.value)
    assert not add.called and not patch_.called


# --- extra photos -------------------------------------------------------------

EXTRA = [
    "https://cdn.wishlist.fit/items/b.webp",
    "https://cdn.wishlist.fit/items/c.webp",
]


@respx.mock
async def test_adding_an_item_sends_extra_photos_only_when_given(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok(
            {
                "id": 9,
                "name": "Lamp",
                "visibility": "public",
                "image_url": "https://cdn.wishlist.fit/items/a.webp",
                "extra_image_urls": EXTRA,
            }
        )
    )

    result = await call(
        "wishlist_add_item",
        {
            "name": "Lamp",
            "image_url": "https://cdn.wishlist.fit/items/a.webp",
            "extra_image_urls": EXTRA,
        },
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["extra_image_urls"] == EXTRA
    assert sent["image_url"] == "https://cdn.wishlist.fit/items/a.webp"
    assert result["extra_image_urls"] == EXTRA

    await call("wishlist_add_item", {"name": "Kettle"})

    assert "extra_image_urls" not in json.loads(route.calls.last.request.content)


@respx.mock
async def test_updating_an_item_sends_extra_photos_only_when_given(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Lamp", "visibility": "public"})
    )

    await call("wishlist_update_item", {"item_id": 7, "name": "Lamp"})
    assert json.loads(route.calls.last.request.content) == {"name": "Lamp"}

    await call(
        "wishlist_update_item",
        {"item_id": 7, "name": "Lamp", "extra_image_urls": None},
    )
    assert json.loads(route.calls.last.request.content) == {"name": "Lamp"}


@respx.mock
async def test_a_list_of_extra_photos_replaces_the_whole_list(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok(
            {
                "id": 7,
                "name": "Lamp",
                "visibility": "public",
                "extra_image_urls": EXTRA,
            }
        )
    )

    result = await call("wishlist_update_item", {"item_id": 7, "extra_image_urls": EXTRA})

    assert json.loads(route.calls.last.request.content) == {"extra_image_urls": EXTRA}
    assert result["extra_image_urls"] == EXTRA


@respx.mock
async def test_an_empty_list_clears_the_extra_photos(call):
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Lamp", "visibility": "public"})
    )

    result = await call("wishlist_update_item", {"item_id": 7, "extra_image_urls": []})

    assert json.loads(route.calls.last.request.content) == {"extra_image_urls": []}
    assert result["extra_image_urls"] == []


@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("wishlist_add_item", {"name": "Lamp"}),
        ("wishlist_update_item", {"item_id": 7}),
    ],
)
@respx.mock
async def test_more_than_four_extra_photos_never_reach_the_api(call, tool, arguments):
    add = respx.post(f"{API}/api/v1/wishlists/mine/items")
    patch_ = respx.patch(f"{API}/api/v1/wishlists/mine/items/7")
    preview = respx.post(f"{API}/api/v1/wishlists/mine/items/link-preview")
    five = [f"https://cdn.wishlist.fit/items/{n}.webp" for n in range(5)]

    with pytest.raises(ToolError) as excinfo:
        await call(tool, {**arguments, "extra_image_urls": five})

    assert "At most 4 extra photos" in str(excinfo.value)
    assert not add.called and not patch_.called and not preview.called


@respx.mock
async def test_four_extra_photos_are_allowed(call):
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok({"id": 1, "name": "Lamp", "visibility": "public"})
    )
    four = [f"https://cdn.wishlist.fit/items/{n}.webp" for n in range(4)]

    await call("wishlist_add_item", {"name": "Lamp", "extra_image_urls": four})

    assert json.loads(route.calls.last.request.content)["extra_image_urls"] == four


@respx.mock
async def test_every_read_exposes_extra_photos_and_defaults_to_an_empty_list(call):
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok(
            {
                "items": [
                    {"id": 1, "name": "Lamp", "extra_image_urls": EXTRA},
                    {"id": 2, "name": "Mug"},
                ]
            }
        )
    )
    respx.get(f"{API}/api/v1/wishlists/mine").mock(
        return_value=ok(
            {
                "items": [
                    {
                        "id": 1,
                        "name": "Lamp",
                        "visibility": "public",
                        "extra_image_urls": EXTRA,
                    },
                    {"id": 2, "name": "Mug", "visibility": "public"},
                ]
            }
        )
    )
    respx.get(f"{API}/api/v1/profiles/sarah").mock(return_value=ok({"username": "sarah"}))

    theirs = await call("wishlist_get_wishlist", {"username": "sarah"})
    mine = await call("wishlist_get_my_wishlist")
    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    assert [i["extra_image_urls"] for i in theirs] == [EXTRA, []]
    assert [i["extra_image_urls"] for i in mine] == [EXTRA, []]
    assert [i["extra_image_urls"] for i in guide["items"]] == [EXTRA, []]


def _guide_profile(**sizes):
    return ok({"username": "sarah", "hidden_from_you": [], **sizes})


@respx.mock
async def test_the_gift_guide_resolves_a_size_source_against_the_profile(call):
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=_guide_profile(shirt_size="M", shoe_size="US 8")
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok(
            {
                "items": [
                    {
                        "id": 1,
                        "name": "Tee",
                        "size": "L",
                        "size_source": "shirt",
                        "color": "Sage",
                        "brand": "Uniqlo",
                    },
                    {"id": 2, "name": "Boots", "size_source": "shoe"},
                ]
            }
        )
    )

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    tee, boots = guide["items"]
    assert tee["effective_size"] == "M", "the profile wins over the item's own text"
    assert tee["size"] == "L" and tee["size_source"] == "shirt"
    assert (tee["color"], tee["brand"]) == ("Sage", "Uniqlo")
    assert boots["effective_size"] == "US 8"
    assert boots["size_source"] == "shoe"


@respx.mock
async def test_the_gift_guide_falls_back_to_the_items_size(call):
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {
                "username": "sarah",
                "hidden_from_you": ["shirt_size"],
                "shirt_size": None,
                "shoe_size": "",
                "pants_size": "32",
            }
        )
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok(
            {
                "items": [
                    # The profile hides the size from this viewer.
                    {"id": 1, "name": "Tee", "size": "L", "size_source": "shirt"},
                    # The profile value is an empty string.
                    {"id": 2, "name": "Boots", "size": "9", "size_source": "shoe"},
                    # No size_source: the item's own text stands.
                    {"id": 3, "name": "Jeans", "size": "34"},
                    # A source with nothing to fall back to.
                    {"id": 4, "name": "Ring", "size_source": "ring"},
                    # Neither a source nor a size.
                    {"id": 5, "name": "Kettle"},
                ]
            }
        )
    )

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    assert [i["effective_size"] for i in guide["items"]] == ["L", "9", "34", None, None]
    assert guide["items"][0]["size_source"] == "shirt"
    assert guide["items"][0]["size"] == "L"


@respx.mock
async def test_the_other_wishlist_tools_return_the_raw_size_fields_only(call):
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok(
            {"items": [{"id": 1, "name": "Tee", "size": "L", "size_source": "shirt"}]}
        )
    )
    respx.get(f"{API}/api/v1/wishlists/mine").mock(
        return_value=ok(
            {
                "items": [
                    {
                        "id": 1,
                        "name": "Tee",
                        "size_source": "shirt",
                        "visibility": "public",
                    }
                ]
            }
        )
    )

    theirs = await call("wishlist_get_wishlist", {"username": "sarah"})
    mine = await call("wishlist_get_my_wishlist")

    assert theirs[0]["size_source"] == "shirt" and "effective_size" not in theirs[0]
    assert mine[0]["size_source"] == "shirt" and "effective_size" not in mine[0]
    assert mine[0]["color"] is None and mine[0]["brand"] is None


@respx.mock
async def test_the_gift_guide_carries_each_items_price(call):
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok({"username": "sarah", "hidden_from_you": []})
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(
        return_value=ok(
            {
                "items": [
                    {
                        "id": 3,
                        "name": "headphones",
                        "price_min": None,
                        "price_max": 3000.0,
                        "price_currency": "PHP",
                    }
                ]
            }
        )
    )

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    item = guide["items"][0]
    assert (item["price_min"], item["price_max"], item["price_currency"]) == (
        None,
        3000.0,
        "PHP",
    )


@respx.mock
async def test_deleting_reports_the_id_it_removed(call):
    respx.delete(f"{API}/api/v1/wishlists/mine/items/9").mock(
        return_value=httpx.Response(204)
    )

    assert await call("wishlist_delete_item", {"item_id": 9}) == {
        "deleted": True,
        "item_id": 9,
    }


@respx.mock
async def test_accepting_an_invite_reports_who_sent_it(call):
    respx.post(f"{API}/api/v1/invites/tok/accept").mock(
        return_value=ok({"invite": {"status": "accepted", "inviter_username": "sarah"}})
    )

    assert await call("wishlist_accept_invite", {"invite_token": "tok"}) == {
        "accepted": True,
        "inviter_username": "sarah",
    }


# --- errors a model can act on -----------------------------------------------


@respx.mock
async def test_a_rate_limit_reaches_the_model_verbatim(call):
    """A bare error code makes a model retry in a loop, which is the behaviour
    the limit exists to stop."""
    respx.get(f"{API}/api/v1/wishlists/mine").mock(
        return_value=err(
            429,
            "rate_limited",
            "rate limit reached, 60 calls per minute. Try again in 34 seconds.",
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_get_my_wishlist")

    assert "Try again in 34 seconds" in str(excinfo.value)


@respx.mock
async def test_a_duplicate_invite_reaches_the_model_verbatim(call):
    respx.post(f"{API}/api/v1/invites").mock(
        return_value=err(
            409,
            "invite_already_pending",
            "An invite to that address is already pending, sent 2026-08-20.",
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_create_invite", {"email": "friend@example.com"})

    assert "already pending" in str(excinfo.value)


@respx.mock
async def test_an_unknown_username_says_what_to_do_next(call):
    respx.get(f"{API}/api/v1/profiles/nobody").mock(
        return_value=err(404, "not_found", "User not found.")
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_get_profile", {"username": "nobody"})

    message = str(excinfo.value)
    assert "wishlist_search_people" in message
    # The API is inconsistent about trailing punctuation, and the join is what a
    # model reads. "User not found Try wishlist_search_people" is one garbled
    # sentence, not two.
    assert "User not found. Try" in message


@respx.mock
@pytest.mark.parametrize(
    ("tool", "method", "path", "arguments"),
    [
        (
            "wishlist_delete_item",
            "DELETE",
            "/api/v1/wishlists/mine/items/9",
            {"item_id": 9},
        ),
        (
            "wishlist_update_item",
            "PATCH",
            "/api/v1/wishlists/mine/items/9",
            {"item_id": 9, "name": "Boots"},
        ),
        (
            "wishlist_accept_circle_request",
            "POST",
            "/api/v1/circle/requests/3/accept",
            {"request_id": 3},
        ),
        (
            "wishlist_decline_circle_request",
            "POST",
            "/api/v1/circle/requests/3/decline",
            {"request_id": 3},
        ),
        (
            "wishlist_answer_nudge",
            "POST",
            "/api/v1/circle/nudges/9/answer",
            {"nudge_id": 9, "answer": "still_current"},
        ),
        (
            "wishlist_dismiss_nudge",
            "POST",
            "/api/v1/circle/nudges/9/dismiss",
            {"nudge_id": 9},
        ),
        (
            "wishlist_accept_invite",
            "POST",
            "/api/v1/invites/tok/accept",
            {"invite_token": "tok"},
        ),
    ],
)
async def test_an_unrelated_not_found_is_not_blamed_on_the_username(
    call, tool, method, path, arguments
):
    """These tools address an item, request, nudge, or invite by id or token,
    never by username. A 404 here means that id or token is gone, and sending a
    model to wishlist_search_people for it is advice for a different problem."""
    respx.route(method=method, url=f"{API}{path}").mock(
        return_value=err(404, "not_found", "Not found.")
    )

    with pytest.raises(ToolError) as excinfo:
        await call(tool, arguments)

    message = str(excinfo.value)
    assert "wishlist_search_people" not in message
    assert message == "Not found."


@respx.mock
async def test_an_expired_session_tells_the_user_to_reconnect(call):
    respx.get(f"{API}/api/v1/profiles/me").mock(
        return_value=err(401, "unauthorized", "Not authenticated")
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_get_my_profile")

    assert "Reconnect the wishlist server" in str(excinfo.value)


@respx.mock
async def test_an_unreachable_api_says_try_again_rather_than_leaking_the_error(call):
    respx.get(f"{API}/api/v1/profiles/me").mock(side_effect=httpx.ConnectError("down"))

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_get_my_profile")

    assert "Try again in a moment" in str(excinfo.value)
    assert "ConnectError" not in str(excinfo.value)


# --- parity with the wishlist API --------------------------------------------
#
# Everything below covers ground the API gained after this server split off, plus
# the three places where the old shaping reported something that was not true.


@respx.mock
async def test_the_gift_guide_carries_the_fields_a_gift_actually_turns_on(call):
    """Sizes alone do not choose a gift. dietary, interests, price comfort, and
    already_own each rule something in or out, and a field this server drops is a
    field the model never learns."""
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {
                "username": "sarah",
                "gender": "female",
                "birthday": {"month": 4, "day": 17},
                "ring_size": "6",
                "gift_format_preference": "experiences",
                "price_comfort": "under_50",
                "interests": [{"category": "collects", "value": "vinyl"}],
                "dietary": ["vegan", "no_alcohol"],
                "already_own": "a record player",
                "delivery_notes": "leave with the neighbour",
                "profile_reviewed_at": "2026-08-20T10:00:00Z",
                "hidden_from_you": [],
                "in_your_circle": True,
            }
        )
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(return_value=ok({"items": []}))

    profile = (await call("wishlist_get_gift_guide", {"username": "sarah"}))["profile"]

    assert profile["dietary"] == ["vegan", "no_alcohol"]
    assert profile["interests"] == [{"category": "collects", "value": "vinyl"}]
    assert profile["birthday"] == {"month": 4, "day": 17}
    assert profile["price_comfort"] == "under_50"
    assert profile["gift_format_preference"] == "experiences"
    assert profile["already_own"] == "a record player"
    assert profile["ring_size"] == "6"
    assert profile["gender"] == "female"
    assert profile["delivery_notes"] == "leave with the neighbour"
    assert profile["profile_reviewed_at"] == "2026-08-20T10:00:00Z"


@respx.mock
async def test_nobody_but_the_owner_is_handed_a_birth_year(call):
    """The API nulls birth_date for everyone else, and GiftProfile has no field
    for it either. Two layers, because a year is not recoverable once stated."""
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {
                "username": "sarah",
                "birth_date": None,
                "birthday": {"month": 4, "day": 17},
                "hidden_from_you": [],
                "in_your_circle": True,
            }
        )
    )

    profile = await call("wishlist_get_profile", {"username": "sarah"})

    assert "birth_date" not in profile
    assert profile["birthday"] == {"month": 4, "day": 17}


@respx.mock
async def test_my_own_profile_keeps_the_year_and_all_eighteen_keys(call):
    respx.get(f"{API}/api/v1/profiles/me").mock(
        return_value=ok(
            {
                "username": "me",
                "birth_date": "1990-04-17",
                "birthday": {"month": 4, "day": 17},
                "dietary": [],
                "interests": [],
                "visibility": {"address": "circle_only", "dietary": "public"},
            }
        )
    )

    profile = await call("wishlist_get_my_profile")

    assert profile["birth_date"] == "1990-04-17"
    assert profile["visibility"]["address"] == "circle_only"
    assert profile["dietary"] == [], "an empty list is an answer, not an absence"


@respx.mock
async def test_search_says_what_you_are_to_each_result(call):
    """Without relationship every row offers the same button, and the agent finds
    out only afterwards that it already had a request pending."""
    respx.get(f"{API}/api/v1/search/people").mock(
        return_value=ok(
            {
                "results": [
                    {
                        "username": "sarah",
                        "display_name": "Sarah",
                        "avatar_url": "https://img.example/a.png",
                        "relationship": "request_sent",
                    }
                ]
            }
        )
    )

    person = (await call("wishlist_search_people", {"query": "sar"}))[0]

    assert person["relationship"] == "request_sent"
    assert person["avatar_url"] == "https://img.example/a.png"


@respx.mock
async def test_a_result_the_api_says_nothing_about_is_not_claimed_as_a_stranger(call):
    """An older API build omits the key. Defaulting to "none" is the safe read
    only because it is also the one that offers to ask rather than to accept."""
    respx.get(f"{API}/api/v1/search/people").mock(
        return_value=ok({"results": [{"username": "sarah", "display_name": None}]})
    )

    assert (await call("wishlist_search_people", {"query": "sar"}))[0][
        "relationship"
    ] == "none"


# --- POST /invites answers two different things ------------------------------


@respx.mock
async def test_inviting_a_stranger_still_reports_an_email(call):
    respx.post(f"{API}/api/v1/invites").mock(
        return_value=ok(
            {
                "invite": {
                    "recipient_email": "new@example.com",
                    "expires_at": "2026-09-01T00:00:00Z",
                }
            }
        )
    )

    outcome = await call("wishlist_create_invite", {"email": "new@example.com"})

    assert outcome["outcome"] == "invite_emailed"
    assert outcome["email"] == "new@example.com"
    assert outcome["expires_at"] == "2026-09-01"


@respx.mock
async def test_inviting_an_address_that_has_an_account_does_not_claim_an_email(call):
    """The bug this replaced. POST /invites answers `request` when the address
    already belongs to someone, and reading only `invite` reported a sent email
    with a blank expiry for a message that was never sent."""
    respx.post(f"{API}/api/v1/invites").mock(
        return_value=ok(
            {
                "request": {
                    "id": 7,
                    "direction": "outgoing",
                    "status": "pending",
                    "username": "sarah",
                    "display_name": "Sarah",
                    "created_at": "2026-08-25T10:00:00Z",
                }
            }
        )
    )

    outcome = await call("wishlist_create_invite", {"email": "sarah@example.com"})

    assert outcome["outcome"] == "request_sent"
    assert outcome["username"] == "sarah"
    assert outcome["request_id"] == 7
    assert outcome["email"] is None, "no address was emailed"
    assert outcome["expires_at"] is None


@respx.mock
async def test_inviting_someone_who_already_asked_you_reports_the_join(call):
    respx.post(f"{API}/api/v1/invites").mock(
        return_value=ok(
            {
                "request": {
                    "id": 7,
                    "direction": "incoming",
                    "status": "accepted",
                    "username": "sarah",
                    "display_name": "Sarah",
                    "created_at": "2026-08-25T10:00:00Z",
                }
            }
        )
    )

    outcome = await call("wishlist_create_invite", {"email": "sarah@example.com"})

    assert outcome["outcome"] == "circle_joined"
    assert outcome["username"] == "sarah"


# --- circle requests ---------------------------------------------------------


@respx.mock
async def test_pending_requests_come_back_in_both_directions(call):
    respx.get(f"{API}/api/v1/circle/requests").mock(
        return_value=ok(
            {
                "incoming": [
                    {
                        "id": 1,
                        "direction": "incoming",
                        "status": "pending",
                        "user_id": 9,
                        "username": "sarah",
                        "display_name": "Sarah",
                        "created_at": "2026-08-25T10:00:00Z",
                    }
                ],
                "outgoing": [
                    {
                        "id": 2,
                        "direction": "outgoing",
                        "status": "pending",
                        "user_id": 10,
                        "username": "tom",
                        "display_name": None,
                        "created_at": "2026-08-24T10:00:00Z",
                    }
                ],
            }
        )
    )

    requests = await call("wishlist_list_circle_requests")

    assert [r["username"] for r in requests["incoming"]] == ["sarah"]
    assert [r["id"] for r in requests["outgoing"]] == [2]
    assert "user_id" not in requests["incoming"][0], "database keys mean nothing here"


@respx.mock
async def test_asking_someone_reports_a_pending_request(call):
    respx.post(f"{API}/api/v1/circle/requests").mock(
        return_value=ok(
            {
                "request": {
                    "id": 4,
                    "direction": "outgoing",
                    "status": "pending",
                    "username": "sarah",
                    "display_name": "Sarah",
                    "created_at": "2026-08-25T10:00:00Z",
                }
            }
        )
    )

    outcome = await call("wishlist_request_circle", {"username": "sarah"})

    assert outcome == {"outcome": "request_sent", "username": "sarah", "request_id": 4}


@respx.mock
async def test_asking_back_settles_it_and_says_so(call):
    """The API answers 200 with an accepted request when they had already asked.
    The client does not carry status codes up, so this reads the request's own
    status. Reporting "request_sent" here would hide that circle_only fields are
    already shared."""
    respx.post(f"{API}/api/v1/circle/requests").mock(
        return_value=ok(
            {
                "request": {
                    "id": 4,
                    "direction": "incoming",
                    "status": "accepted",
                    "username": "sarah",
                    "display_name": "Sarah",
                    "created_at": "2026-08-25T10:00:00Z",
                }
            }
        )
    )

    outcome = await call("wishlist_request_circle", {"username": "sarah"})

    assert outcome["outcome"] == "circle_joined"
    assert outcome["request_id"] is None


@respx.mock
async def test_accepting_and_declining_hit_their_own_endpoints(call):
    accept = respx.post(f"{API}/api/v1/circle/requests/3/accept").mock(
        return_value=ok({"request": {"username": "sarah", "status": "accepted"}})
    )
    decline = respx.post(f"{API}/api/v1/circle/requests/5/decline").mock(
        return_value=ok({"request": {"username": "tom", "status": "declined"}})
    )

    accepted = await call("wishlist_accept_circle_request", {"request_id": 3})
    declined = await call("wishlist_decline_circle_request", {"request_id": 5})

    assert accepted == {"outcome": "accepted", "username": "sarah"}
    assert declined == {"outcome": "declined", "username": "tom"}
    assert accept.called and decline.called


@respx.mock
async def test_a_refusal_from_the_api_reaches_the_model_as_a_sentence(call):
    respx.post(f"{API}/api/v1/circle/requests").mock(
        return_value=err(409, "request_already_pending", "You already asked Sarah.")
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_request_circle", {"username": "sarah"})

    assert "already asked Sarah" in str(excinfo.value)


# --- removing a circle member ------------------------------------------------


@respx.mock
async def test_removing_a_member_resolves_the_username_first(call):
    """Every other tool addresses people by username. Taking a raw database id
    for the one destructive call is how the wrong person gets removed."""
    respx.get(f"{API}/api/v1/circle/members").mock(
        return_value=ok(
            {
                "members": [
                    {"user_id": 9, "username": "sarah", "display_name": "Sarah"},
                    {"user_id": 10, "username": "tom", "display_name": None},
                ]
            }
        )
    )
    delete = respx.delete(f"{API}/api/v1/circle/members/10").mock(return_value=ok(None))

    outcome = await call("wishlist_remove_circle_member", {"username": "tom"})

    assert outcome == {"removed": True, "username": "tom"}
    assert delete.called


@respx.mock
async def test_removing_someone_who_is_not_in_the_circle_deletes_nothing(call):
    respx.get(f"{API}/api/v1/circle/members").mock(
        return_value=ok({"members": [{"user_id": 9, "username": "sarah"}]})
    )
    delete = respx.delete(url__regex=rf"{API}/api/v1/circle/members/\d+").mock(
        return_value=ok(None)
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_remove_circle_member", {"username": "tom"})

    assert "not in your circle" in str(excinfo.value)
    assert not delete.called


# --- blocking -----------------------------------------------------------


@respx.mock
async def test_blocking_resolves_the_username_via_the_profile_not_the_circle(call):
    """The person being blocked is usually not a circle member -- that is the
    point -- so this must not reuse the circle-only lookup removal does."""
    respx.get(f"{API}/api/v1/profiles/tom").mock(
        return_value=ok({"user_id": 10, "username": "tom"})
    )
    post = respx.post(f"{API}/api/v1/circle/blocks").mock(
        return_value=ok({"blocked_user_id": 10})
    )

    outcome = await call("wishlist_block_user", {"username": "tom"})

    assert outcome == {"blocked": True, "username": "tom"}
    assert post.calls.last.request.content == b'{"user_id":10}'


@respx.mock
async def test_blocking_an_unknown_username_fails_before_any_block_call(call):
    respx.get(f"{API}/api/v1/profiles/ghost").mock(
        return_value=err(404, "not_found", "User not found")
    )
    post = respx.post(f"{API}/api/v1/circle/blocks").mock(return_value=ok({}))

    with pytest.raises(ToolError):
        await call("wishlist_block_user", {"username": "ghost"})

    assert not post.called


@respx.mock
async def test_unblocking_resolves_the_username_and_deletes(call):
    respx.get(f"{API}/api/v1/profiles/tom").mock(
        return_value=ok({"user_id": 10, "username": "tom"})
    )
    delete = respx.delete(f"{API}/api/v1/circle/blocks/10").mock(return_value=ok(None))

    outcome = await call("wishlist_unblock_user", {"username": "tom"})

    assert outcome == {"blocked": False, "username": "tom"}
    assert delete.called


@respx.mock
async def test_list_blocked_has_no_avatar_field(call):
    """Mirrors wishlist_list_circle: a picture is nothing to act on here."""
    respx.get(f"{API}/api/v1/circle/blocks").mock(
        return_value=ok(
            {
                "blocked": [
                    {
                        "user_id": 9,
                        "username": "sarah",
                        "display_name": "Sarah",
                        "avatar_url": "https://cdn.example.com/sarah.webp",
                        "created_at": "2026-10-17T00:00:00Z",
                    }
                ]
            }
        )
    )

    blocked = (await call("wishlist_list_blocked"))[0]

    assert blocked == {"username": "sarah", "display_name": "Sarah"}


@respx.mock
async def test_the_circle_list_does_not_invent_a_join_date(call):
    """The members endpoint records none. An empty string dressed up as a date is
    worse than its absence, and the old shape shipped one on every row."""
    respx.get(f"{API}/api/v1/circle/members").mock(
        return_value=ok(
            {"members": [{"user_id": 9, "username": "sarah", "display_name": "Sarah"}]}
        )
    )

    member = (await call("wishlist_list_circle"))[0]

    assert member == {"username": "sarah", "display_name": "Sarah"}


# --- profile writes ----------------------------------------------------------


@respx.mock
async def test_a_size_off_the_list_reaches_the_model_as_a_sentence(call):
    message = (
        "9 is not a shoe size the app lists. Use a size like US 10.5, UK 9, "
        "or EU 42, and put anything else in shoe_size_note."
    )
    respx.patch(f"{API}/api/v1/profiles/me").mock(
        return_value=err(422, "invalid_size", message)
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_update_my_profile", {"shoe_size": "9"})

    assert message in str(excinfo.value)


@respx.mock
async def test_the_new_profile_fields_reach_the_api(call):
    route = respx.patch(f"{API}/api/v1/profiles/me").mock(
        return_value=ok({"username": "me", "visibility": {}})
    )

    await call(
        "wishlist_update_my_profile",
        {
            "birth_date": "1990-04-17",
            "ring_size": "6",
            "price_comfort": "under_50",
            "gift_format_preference": "experiences",
            "interests": [{"category": "collects", "value": "vinyl"}],
            "dietary": ["vegan"],
            "delivery_notes": "leave with the neighbour",
            "already_own": "a record player",
            "gender": "non_binary",
        },
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["gender"] == "non_binary"
    assert "pronouns" not in sent
    assert sent["birth_date"] == "1990-04-17"
    assert sent["interests"] == [{"category": "collects", "value": "vinyl"}]
    assert sent["dietary"] == ["vegan"]
    assert sent["already_own"] == "a record player"
    assert sent["ring_size"] == "6"


@respx.mock
async def test_an_empty_dietary_list_is_sent_rather_than_dropped(call):
    """None means unanswered and [] means nothing applies. Dropping the empty
    list would leave a stale rule in place with no way to clear it."""
    route = respx.patch(f"{API}/api/v1/profiles/me").mock(
        return_value=ok({"username": "me", "visibility": {}})
    )

    await call("wishlist_update_my_profile", {"dietary": []})

    assert json.loads(route.calls.last.request.content) == {"dietary": []}


@respx.mock
async def test_fields_the_caller_left_alone_are_never_sent(call):
    """An explicit null would clear a field the user never mentioned."""
    route = respx.patch(f"{API}/api/v1/profiles/me").mock(
        return_value=ok({"username": "me", "visibility": {}})
    )

    await call("wishlist_update_my_profile", {"shirt_size": "L"})

    assert json.loads(route.calls.last.request.content) == {"shirt_size": "L"}


# --- nudges ------------------------------------------------------------------


def _nudge_payload(**over):
    base = {
        "id": 9,
        "direction": "incoming",
        "status": "pending",
        "prompt": "list_current",
        "question": "Is your wishlist still up to date?",
        "signed": True,
        "answer": None,
        "answer_label": None,
        "user_id": 42,
        "username": "sarah",
        "display_name": "Sarah",
        "item": None,
        "created_at": "2026-09-05T10:00:00Z",
        "answered_at": None,
    }
    base.update(over)
    return base


@respx.mock
async def test_the_prompt_catalogue_comes_from_the_api_not_from_here(call):
    """The wording is the API's. A key invented here is refused, and a question
    reworded here is a different question from the one the recipient reads."""
    respx.get(f"{API}/api/v1/circle/nudges/prompts").mock(
        return_value=ok(
            {
                "prompts": [
                    {
                        "prompt": "item_still_wanted",
                        "question": "Do you still want this?",
                        "summary": "Ask about one item on their list",
                        "requires_item": True,
                        "answers": [
                            {"answer": "still_want_it", "label": "Still want it"},
                            {"answer": "already_have_it", "label": "Already have it"},
                        ],
                    }
                ]
            }
        )
    )

    prompts = await call("wishlist_list_nudge_prompts")

    assert prompts[0]["requires_item"] is True
    assert [a["answer"] for a in prompts[0]["answers"]] == [
        "still_want_it",
        "already_have_it",
    ]


@respx.mock
async def test_nudges_come_back_in_both_directions_without_database_keys(call):
    respx.get(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "incoming": [_nudge_payload()],
                "outgoing": [
                    _nudge_payload(
                        id=10,
                        direction="outgoing",
                        status="answered",
                        answer="still_current",
                        answer_label="Yes, it's current",
                        answered_at="2026-09-06T09:00:00Z",
                    )
                ],
            }
        )
    )

    nudges = await call("wishlist_list_nudges")

    assert [n["id"] for n in nudges["incoming"]] == [9]
    assert nudges["outgoing"][0]["answer_label"] == "Yes, it's current"
    assert "user_id" not in nudges["incoming"][0], "database keys mean nothing here"


@respx.mock
async def test_a_list_scoped_question_sends_no_item_id(call):
    """An explicit null is refused by the API, and inventing an id would ask about
    the wrong thing."""
    route = respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok({"nudge": _nudge_payload(direction="outgoing")})
    )

    await call("wishlist_send_nudge", {"username": "sarah", "prompt": "list_current"})

    assert json.loads(route.calls.last.request.content) == {
        "username": "sarah",
        "prompt": "list_current",
        "signed": False,
    }


@respx.mock
async def test_an_item_scoped_question_carries_the_item_and_reports_it_back(call):
    route = respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "nudge": _nudge_payload(
                    direction="outgoing",
                    prompt="item_still_wanted",
                    question="Do you still want this?",
                    item={
                        "id": 7,
                        "name": "Merino socks",
                        "url": None,
                        "image_url": None,
                    },
                )
            }
        )
    )

    nudge = await call(
        "wishlist_send_nudge",
        {"username": "sarah", "prompt": "item_still_wanted", "item_id": 7},
    )

    assert json.loads(route.calls.last.request.content)["item_id"] == 7
    assert nudge["item"]["name"] == "Merino socks"


@respx.mock
async def test_a_color_question_sends_the_choice_and_reads_it_back(call):
    route = respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "nudge": _nudge_payload(
                    direction="outgoing",
                    prompt="item_other_color",
                    question="Would this be okay in navy?",
                    choice="Navy",
                    item={
                        "id": 7,
                        "name": "Fleece jacket",
                        "url": None,
                        "image_url": None,
                    },
                )
            }
        )
    )

    nudge = await call(
        "wishlist_send_nudge",
        {
            "username": "sarah",
            "prompt": "item_other_color",
            "item_id": 7,
            "choice": "Navy",
        },
    )

    body = json.loads(route.calls.last.request.content)
    assert body["choice"] == "Navy"
    assert nudge["choice"] == "Navy"
    assert nudge["question"] == "Would this be okay in navy?"


@respx.mock
async def test_a_nudge_without_a_choice_sends_no_choice_key(call):
    route = respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok({"nudge": _nudge_payload(direction="outgoing")})
    )

    await call("wishlist_send_nudge", {"username": "sarah", "prompt": "list_current"})

    assert "choice" not in json.loads(route.calls.last.request.content)


@respx.mock
async def test_the_item_questions_and_their_answers_parse(call):
    """A new prompt or answer key the server sends must not fail the whole list."""
    respx.get(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "incoming": [
                    _nudge_payload(
                        prompt="item_more_detail",
                        question="Could you add more detail to this one?",
                    )
                ],
                "outgoing": [
                    _nudge_payload(
                        direction="outgoing",
                        prompt="item_other_size",
                        question="Would this work in size M?",
                        choice="M",
                        status="answered",
                        answer="only_as_listed",
                        answer_label="Only as listed",
                    )
                ],
            }
        )
    )

    nudges = await call("wishlist_list_nudges")

    assert nudges["incoming"][0]["prompt"] == "item_more_detail"
    assert nudges["outgoing"][0]["answer"] == "only_as_listed"
    assert nudges["outgoing"][0]["choice"] == "M"


@respx.mock
async def test_an_item_the_owner_deleted_reads_as_gone_rather_than_as_nothing(call):
    """A null id is the API saying the item is gone, which answers the question.
    Dropping the object would report the nudge as list-scoped."""
    respx.get(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "incoming": [],
                "outgoing": [
                    _nudge_payload(
                        direction="outgoing",
                        prompt="item_still_wanted",
                        item={
                            "id": None,
                            "name": "This item was removed",
                            "url": None,
                            "image_url": None,
                        },
                    )
                ],
            }
        )
    )

    nudges = await call("wishlist_list_nudges")

    assert nudges["outgoing"][0]["item"]["id"] is None


@respx.mock
async def test_answering_and_dismissing_hit_their_own_endpoints(call):
    answer = respx.post(f"{API}/api/v1/circle/nudges/9/answer").mock(
        return_value=ok(
            {
                "nudge": _nudge_payload(
                    status="answered",
                    answer="still_current",
                    answer_label="Yes, it's current",
                )
            }
        )
    )
    dismiss = respx.post(f"{API}/api/v1/circle/nudges/11/dismiss").mock(
        return_value=ok({"nudge": _nudge_payload(id=11, status="dismissed")})
    )

    answered = await call(
        "wishlist_answer_nudge", {"nudge_id": 9, "answer": "still_current"}
    )
    dismissed = await call("wishlist_dismiss_nudge", {"nudge_id": 11})

    assert json.loads(answer.calls.last.request.content) == {"answer": "still_current"}
    assert answered["status"] == "answered"
    assert dismissed["status"] == "dismissed"
    assert dismiss.called


@respx.mock
async def test_a_quiet_period_refusal_reaches_the_model_as_a_sentence(call):
    """The message names the wait. A bare code makes a model retry, which is the
    behaviour the quiet period exists to stop."""
    respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=err(
            409,
            "nudge_cooldown",
            "You already nudged this person today. You can nudge them again in 6 hours.",
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_send_nudge", {"username": "sarah", "prompt": "list_current"})

    assert "again in 6 hours" in str(excinfo.value)


async def test_an_answer_that_belongs_to_another_question_never_leaves_here(call):
    """The seven answer keys are one enum across four questions, so the pairing is
    the API's to enforce. What this proves is that a key outside the enum entirely
    is refused by the schema before a request is made."""
    with pytest.raises(ToolError):
        await call("wishlist_answer_nudge", {"nudge_id": 9, "answer": "maybe_next_year"})


@respx.mock
async def test_a_nudge_is_sent_anonymously_unless_the_user_asks_otherwise(call):
    """The default has to survive the wire, not just the signature. Asking about
    an item under the user's name tells the recipient who is buying it."""
    route = respx.post(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok({"nudge": _nudge_payload(direction="outgoing", signed=False)})
    )

    await call("wishlist_send_nudge", {"username": "sarah", "prompt": "add_ideas"})
    assert json.loads(route.calls.last.request.content)["signed"] is False

    await call(
        "wishlist_send_nudge",
        {"username": "sarah", "prompt": "add_ideas", "signed": True},
    )
    assert json.loads(route.calls.last.request.content)["signed"] is True


@respx.mock
async def test_an_anonymous_incoming_nudge_carries_no_username(call):
    """The server withholds it, and the tool passes the absence through rather
    than substituting anything. A model that gets a name here would report one."""
    respx.get(f"{API}/api/v1/circle/nudges").mock(
        return_value=ok(
            {
                "incoming": [
                    _nudge_payload(signed=False, username=None, display_name=None)
                ],
                "outgoing": [],
            }
        )
    )

    nudges = await call("wishlist_list_nudges")

    assert nudges["incoming"][0]["username"] is None
    assert nudges["incoming"][0]["signed"] is False
    # The row the model reads must not name anyone anywhere.
    assert "sarah" not in str(nudges["incoming"][0])


# --- photo upload ------------------------------------------------------------

# The smallest valid PNG: one transparent pixel.
PIXEL_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
UPLOADED = {
    "url": "https://storage.googleapis.com/wishlist-media/item/abc.webp",
    "width": 1,
    "height": 1,
    "bytes": 44,
}


def _upload_route():
    return respx.post(f"{API}/api/v1/media/images").mock(
        return_value=httpx.Response(201, json={"data": UPLOADED})
    )


@respx.mock
async def test_an_upload_sends_the_decoded_bytes_as_multipart(call, bearer):
    import base64

    route = _upload_route()

    result = await call(
        "wishlist_upload_image", {"image_base64": PIXEL_PNG, "purpose": "item"}
    )

    assert result == UPLOADED
    request = route.calls.last.request
    assert request.headers["authorization"] == bearer
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    body = request.content
    assert base64.b64decode(PIXEL_PNG) in body
    assert b'name="purpose"\r\n\r\nitem' in body


@respx.mock
async def test_a_data_uri_and_line_breaks_are_accepted(call):
    import base64

    route = _upload_route()
    wrapped = "\n".join(PIXEL_PNG[i : i + 20] for i in range(0, len(PIXEL_PNG), 20))

    await call(
        "wishlist_upload_image",
        {"image_base64": f"data:image/png;base64,{wrapped}", "purpose": "avatar"},
    )

    assert base64.b64decode(PIXEL_PNG) in route.calls.last.request.content


@respx.mock
async def test_a_photo_between_2_and_8_mb_is_accepted(call):
    """Previously rejected at the old 2 MB cap; now within the 8 MB limit that
    matches the API's own MAX_UPLOAD_BYTES."""
    import base64
    import os

    route = _upload_route()
    decoded = os.urandom(4 * 1024 * 1024)
    value = base64.b64encode(decoded).decode()

    result = await call(
        "wishlist_upload_image", {"image_base64": value, "purpose": "item"}
    )

    assert result == UPLOADED
    assert decoded in route.calls.last.request.content


@pytest.mark.parametrize(
    "value,fragment",
    [
        ("", "is empty"),
        ("data:image/png;base64,", "is empty"),
        ("/Users/me/photo.jpg", "not valid base64"),
        ("https://example.com/a.png", "not valid base64"),
        ("A" * ((8 * 1024 * 1024 + 2) // 3 * 4 + 4), "over 8 MB"),
    ],
)
@respx.mock
async def test_an_argument_that_cannot_be_uploaded_never_reaches_the_api(
    call, value, fragment
):
    """Refused here, so a garbled argument does not spend an upload from the
    user's rate limit."""
    route = _upload_route()

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_upload_image", {"image_base64": value, "purpose": "item"})

    assert fragment in str(excinfo.value)
    assert not route.called


async def test_purpose_is_one_of_two_values(call):
    with pytest.raises(ToolError):
        await call(
            "wishlist_upload_image", {"image_base64": PIXEL_PNG, "purpose": "banner"}
        )


@pytest.mark.parametrize(
    "status,code,message",
    [
        (400, "invalid_image", "That file could not be read as a photo: truncated"),
        (413, "image_too_large", "Photos must be under 8 MB."),
        (429, "upload_limit_reached", "Upload limit reached. Try again in 60 seconds."),
    ],
)
@respx.mock
async def test_upload_errors_reach_the_model_verbatim(call, status, code, message):
    respx.post(f"{API}/api/v1/media/images").mock(return_value=err(status, code, message))

    with pytest.raises(ToolError) as excinfo:
        await call(
            "wishlist_upload_image", {"image_base64": PIXEL_PNG, "purpose": "item"}
        )

    assert message in str(excinfo.value)


@respx.mock
async def test_a_refused_photo_link_reaches_the_model_verbatim(call):
    """The API refuses a link the web app could not draw. The model has no screen
    to notice a blank tile on, so the reason has to arrive as words."""
    respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=err(
            422,
            "photo_url_invalid",
            "Photo links need to start with http:// or https://.",
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call(
            "wishlist_add_item",
            {"name": "mug", "image_url": "data:image/png;base64,AAAA"},
        )

    assert "http:// or https://" in str(excinfo.value)


# --- the README is part of the interface --------------------------------------


async def test_the_readme_lists_exactly_the_tools_that_exist():
    """The table is what a reader trusts before connecting anything. A tool added
    without a row, or a row left behind after a rename, is the same class of drift
    this server keeps having with the API."""
    readme = (pathlib.Path(__file__).resolve().parents[1] / "README.md").read_text()
    documented = set(re.findall(r"^\| `(wishlist_\w+)`", readme, re.MULTILINE))

    async with Client(build_server()) as client:
        registered = {t.name for t in await client.list_tools()}

    assert documented == registered


# --- calendar, reminders, notifications --------------------------------------


@respx.mock
async def test_upcoming_occasions_carries_the_person_and_never_a_birth_year(call):
    respx.get(f"{API}/api/v1/calendar/upcoming").mock(
        return_value=ok(
            {
                "window_days": 90,
                "from_date": "2026-09-06",
                "to_date": "2026-12-05",
                "occasions": [
                    {
                        "kind": "birthday",
                        "key": "birthday:alice",
                        "date": "2026-09-14",
                        "days_away": 8,
                        "title": "Alice Rivera's birthday",
                        "person": {
                            "username": "alice",
                            "display_name": "Alice Rivera",
                            "avatar_url": None,
                        },
                        "wishlist_url": "/alice",
                    },
                    {
                        "kind": "holiday",
                        "key": "holiday:christmas",
                        "date": "2026-12-25",
                        "days_away": 110,
                        "title": "Christmas Day",
                        "person": None,
                        "wishlist_url": None,
                    },
                ],
            }
        )
    )

    result = _plain(await call("wishlist_upcoming_occasions"))

    assert result["from_date"] == "2026-09-06"
    birthday, holiday = result["occasions"]
    assert birthday["person"]["username"] == "alice"
    assert birthday["days_away"] == 8
    assert holiday["person"] is None
    # The API never sends one, and nothing here invents one.
    assert "1990" not in json.dumps(result)


@respx.mock
async def test_the_occasion_window_is_capped(call):
    route = respx.get(f"{API}/api/v1/calendar/upcoming").mock(
        return_value=ok({"from_date": "", "to_date": "", "occasions": []})
    )

    await call("wishlist_upcoming_occasions", {"days": 9000})

    assert route.calls.last.request.url.params["days"] == "365"


@respx.mock
async def test_listing_notifications_does_not_mark_them_read(call):
    listing = respx.get(f"{API}/api/v1/notifications").mock(
        return_value=ok(
            {
                "unread_count": 1,
                "notifications": [
                    {
                        "id": 7,
                        "kind": "occasion_reminder",
                        "title": "Alice Rivera's birthday is in 7 days",
                        "body": "14 September.",
                        "link_url": "/alice",
                        "payload": {"kind": "birthday"},
                        "read_at": None,
                        "created_at": "2026-09-07T09:00:00Z",
                    }
                ],
            }
        )
    )
    read_all = respx.post(f"{API}/api/v1/notifications/read-all").mock(
        return_value=ok({"marked_read": 1})
    )

    result = _plain(await call("wishlist_list_notifications"))

    assert result["unread_count"] == 1
    assert result["notifications"][0]["id"] == 7
    assert listing.called
    assert not read_all.called


@respx.mock
async def test_marking_one_read_addresses_that_id(call):
    route = respx.post(f"{API}/api/v1/notifications/7/read").mock(
        return_value=ok({"notification": {"id": 7}})
    )

    result = _plain(
        await call("wishlist_mark_notifications_read", {"notification_id": 7})
    )

    assert route.called
    assert result["marked_read"] == 1


@respx.mock
async def test_marking_all_read_reports_what_actually_moved(call):
    respx.post(f"{API}/api/v1/notifications/read-all").mock(
        return_value=ok({"marked_read": 0})
    )

    result = _plain(await call("wishlist_mark_notifications_read"))

    # Zero is success: they were already read.
    assert result["marked_read"] == 0


@respx.mock
async def test_reminder_preferences_fall_back_to_the_documented_defaults(call):
    """A response missing a key must not become False by accident."""
    respx.get(f"{API}/api/v1/reminders/preferences").mock(
        return_value=ok({"preferences": {}})
    )

    result = _plain(await call("wishlist_get_reminder_preferences"))

    assert result == {
        "email_enabled": True,
        "lead_days": [7, 1],
        "region": "US",
        "birthday_reminders": True,
        "holiday_reminders": True,
    }


@respx.mock
async def test_updating_preferences_sends_only_what_was_set(call):
    route = respx.patch(f"{API}/api/v1/reminders/preferences").mock(
        return_value=ok(
            {
                "preferences": {
                    "email_enabled": True,
                    "lead_days": [14, 1],
                    "region": "GB",
                    "birthday_reminders": True,
                    "holiday_reminders": True,
                }
            }
        )
    )

    await call("wishlist_update_reminder_preferences", {"region": "GB"})

    assert json.loads(route.calls.last.request.content) == {"region": "GB"}


@respx.mock
async def test_updating_preferences_with_nothing_to_change_is_refused(call):
    route = respx.patch(f"{API}/api/v1/reminders/preferences")

    with pytest.raises(ToolError, match="Nothing to change"):
        await call("wishlist_update_reminder_preferences")

    assert not route.called


@respx.mock
async def test_an_unsupported_region_never_reaches_the_api(call):
    """Region is a Literal, so the client rejects it before a request goes out."""
    route = respx.patch(f"{API}/api/v1/reminders/preferences")

    with pytest.raises(ToolError):
        await call("wishlist_update_reminder_preferences", {"region": "ZZ"})

    assert not route.called


# --- groups ------------------------------------------------------------------

ORGANIZER = {
    "user_id": 1,
    "username": "alice",
    "display_name": "Alice",
    "avatar_url": None,
}
EVENT = {"id": 3, "group_id": 4, "name": "Gift swap", "date": "2026-12-19", "time": None}
GROUP = {
    "id": 4,
    "name": "Family",
    "icon_url": None,
    "organizer": ORGANIZER,
    "member_count": 3,
    "my_role": "member",
    "share_private_details": False,
    "events": [EVENT],
    "created_at": "2026-11-01T10:00:00Z",
}
GROUP_ITEM = {
    "id": 21,
    "user_id": 1,
    "name": "Wool socks",
    "visibility": "circle_only",
    "audience": None,
    "is_reserved": False,
    "reserved_by_you": False,
    "shared_as": "group",
    "created_at": "2026-11-01T10:00:00Z",
}
MEMBER = {
    **ORGANIZER,
    "role": "organizer",
    "joined_at": "2026-11-01T10:00:00Z",
    "group_item_count": 1,
    "public_item_count": 0,
    "shares_private_details": True,
    "preview_items": [GROUP_ITEM],
}


@respx.mock
async def test_listing_groups_unwraps_the_array_and_drops_database_keys(call):
    route = respx.get(f"{API}/api/v1/groups").mock(return_value=ok({"groups": [GROUP]}))

    groups = await call("wishlist_list_groups")

    assert route.called
    assert [g["id"] for g in groups] == [4]
    assert groups[0]["organizer"] == {
        "username": "alice",
        "display_name": "Alice",
        "avatar_url": None,
    }
    assert groups[0]["events"][0]["name"] == "Gift swap"


@respx.mock
async def test_a_group_comes_with_its_members_in_one_call(call):
    one = respx.get(f"{API}/api/v1/groups/4").mock(return_value=ok(GROUP))
    members = respx.get(f"{API}/api/v1/groups/4/members").mock(
        return_value=ok({"members": [MEMBER]})
    )

    group = await call("wishlist_get_group", {"group_id": 4})

    assert one.called and members.called
    assert group["name"] == "Family"
    assert group["member_count"] == 3
    member = group["members"][0]
    assert member["username"] == "alice"
    assert member["role"] == "organizer"
    assert "user_id" not in member
    assert member["preview_items"][0]["shared_as"] == "group"
    assert "audience" not in member["preview_items"][0]


@respx.mock
async def test_a_member_wishlist_carries_shared_as_and_the_shared_details(call):
    route = respx.get(f"{API}/api/v1/groups/4/members/alice/wishlist").mock(
        return_value=ok(
            {
                "member": MEMBER,
                "details": {
                    "birthday": {"month": 12, "day": 19},
                    "shirt_size": "M",
                    "shoe_size": None,
                    "pants_size": None,
                    "ring_size": None,
                    "allergies": "Peanuts",
                    "dietary": ["vegetarian"],
                    "address": "1 Main St, Manila, PH",
                },
                "items": [GROUP_ITEM, {**GROUP_ITEM, "id": 22, "shared_as": "public"}],
            }
        )
    )

    result = await call(
        "wishlist_get_group_member_wishlist", {"group_id": 4, "username": "alice"}
    )

    assert route.called
    assert result["member"]["username"] == "alice"
    assert [i["shared_as"] for i in result["items"]] == ["group", "public"]
    assert result["details"]["birthday"] == {"month": 12, "day": 19}
    assert result["details"]["address"] == "1 Main St, Manila, PH"


@respx.mock
async def test_a_member_wishlist_with_nothing_shared_has_null_details(call):
    respx.get(f"{API}/api/v1/groups/4/members/alice/wishlist").mock(
        return_value=ok({"member": MEMBER, "details": None, "items": []})
    )

    result = await call(
        "wishlist_get_group_member_wishlist", {"group_id": 4, "username": "alice"}
    )

    assert result["details"] is None
    assert result["items"] == []


@respx.mock
async def test_a_member_username_cannot_escape_its_path_segment(call):
    route = respx.route(method="GET").mock(
        return_value=ok({"member": MEMBER, "details": None, "items": []})
    )

    await call(
        "wishlist_get_group_member_wishlist",
        {"group_id": 4, "username": "../../../circle/members"},
    )

    raw = route.calls.last.request.url.raw_path
    assert raw == b"/api/v1/groups/4/members/..%2F..%2F..%2Fcircle%2Fmembers/wishlist"


@respx.mock
async def test_a_member_not_in_the_group_is_reported_without_a_search_hint(call):
    respx.get(f"{API}/api/v1/groups/4/members/zed/wishlist").mock(
        return_value=err(404, "member_not_found", "That person isn't in this group.")
    )

    with pytest.raises(ToolError) as excinfo:
        await call(
            "wishlist_get_group_member_wishlist", {"group_id": 4, "username": "zed"}
        )

    assert "isn't in this group" in str(excinfo.value)
    assert "wishlist_search_people" not in str(excinfo.value)


@respx.mock
async def test_group_events_unwrap_and_carry_the_group_name(call):
    route = respx.get(f"{API}/api/v1/groups/events").mock(
        return_value=ok({"events": [{**EVENT, "group_name": "Family"}]})
    )

    events = await call("wishlist_list_group_events")

    assert route.called
    assert events == [{**EVENT, "group_name": "Family"}]


@respx.mock
async def test_group_invites_waiting_on_you_unwrap_by_id(call):
    route = respx.get(f"{API}/api/v1/group-invites").mock(
        return_value=ok(
            {
                "invites": [
                    {
                        "id": 8,
                        "group_id": 4,
                        "group_name": "Family",
                        "group_icon_url": None,
                        "organizer": ORGANIZER,
                        "member_count": 3,
                        "sent_at": "2026-11-10T10:00:00Z",
                    }
                ]
            }
        )
    )

    invites = await call("wishlist_list_group_invites")

    assert route.called
    assert invites[0]["id"] == 8
    assert invites[0]["organizer"]["username"] == "alice"
    assert "user_id" not in invites[0]["organizer"]


@respx.mock
async def test_accepting_a_group_invite_keeps_private_details_private_by_default(call):
    route = respx.post(f"{API}/api/v1/group-invites/received/8/accept").mock(
        return_value=ok({"group_id": 4})
    )

    joined = await call("wishlist_accept_group_invite", {"invite_id": 8})

    assert json.loads(route.calls.last.request.content) == {
        "share_private_details": False
    }
    assert joined == {"group_id": 4, "share_private_details": False}


@respx.mock
async def test_accepting_a_group_invite_can_share_private_details(call):
    route = respx.post(f"{API}/api/v1/group-invites/received/8/accept").mock(
        return_value=ok({"group_id": 4})
    )

    joined = await call(
        "wishlist_accept_group_invite", {"invite_id": 8, "share_private_details": True}
    )

    assert json.loads(route.calls.last.request.content) == {"share_private_details": True}
    assert joined["share_private_details"] is True


@respx.mock
async def test_declining_a_group_invite_hits_its_own_endpoint(call):
    route = respx.post(f"{API}/api/v1/group-invites/received/8/decline").mock(
        return_value=ok(None)
    )

    declined = await call("wishlist_decline_group_invite", {"invite_id": 8})

    assert route.called
    assert declined == {"declined": True, "invite_id": 8}


@respx.mock
async def test_a_group_invite_refusal_reaches_the_model_as_a_sentence(call):
    respx.post(f"{API}/api/v1/group-invites/received/8/accept").mock(
        return_value=err(
            403,
            "invite_email_mismatch",
            "This invite was sent to a different email address.",
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call("wishlist_accept_group_invite", {"invite_id": 8})

    assert "different email address" in str(excinfo.value)


async def test_the_group_tools_carry_the_right_annotations():
    async with Client(build_server()) as client:
        tools = {t.name: t for t in await client.list_tools()}

    for name in (
        "wishlist_list_groups",
        "wishlist_get_group",
        "wishlist_get_group_member_wishlist",
        "wishlist_list_group_events",
        "wishlist_list_group_invites",
    ):
        assert tools[name].annotations.readOnlyHint is True, name
    for name in ("wishlist_accept_group_invite", "wishlist_decline_group_invite"):
        assert tools[name].annotations.readOnlyHint is False, name
        assert tools[name].annotations.destructiveHint is False, name


# --- running a group ---------------------------------------------------------

ORGANIZED = {**GROUP, "my_role": "organizer", "organizer": ORGANIZER}
BOB = {
    **MEMBER,
    "user_id": 2,
    "username": "bob",
    "display_name": "Bob",
    "role": "member",
    "preview_items": [],
}
SENT_INVITE = {
    "id": 9,
    "group_id": 4,
    "email": "carol@example.com",
    "status": "pending",
    "has_account": False,
    "email_failed": False,
    "sent_at": "2026-11-20T10:00:00Z",
    "expires_at": "2026-12-04T10:00:00Z",
}
ALLOWANCE = {"remaining_today": 28, "daily_limit": 30}


@respx.mock
async def test_creating_a_group_sends_only_what_was_given(call):
    route = respx.post(f"{API}/api/v1/groups").mock(
        return_value=httpx.Response(201, json={"data": ORGANIZED})
    )

    group = await call("wishlist_create_group", {"name": "Family"})

    assert json.loads(route.calls.last.request.content) == {"name": "Family"}
    assert group["my_role"] == "organizer"
    assert "user_id" not in group["organizer"]


@respx.mock
async def test_clearing_a_group_icon_sends_an_explicit_null(call):
    route = respx.patch(f"{API}/api/v1/groups/4").mock(return_value=ok(ORGANIZED))

    await call("wishlist_update_group", {"group_id": 4, "clear_icon": True})

    assert json.loads(route.calls.last.request.content) == {"icon_url": None}


async def test_updating_a_group_with_nothing_to_change_calls_nothing(call):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.route()
        with pytest.raises(ToolError, match="Nothing to change"):
            await call("wishlist_update_group", {"group_id": 4})
        with pytest.raises(ToolError, match="not both"):
            await call(
                "wishlist_update_group",
                {"group_id": 4, "icon_url": "https://x.test/a.png", "clear_icon": True},
            )
    assert not route.called


@respx.mock
async def test_deleting_a_group_reports_the_id(call):
    route = respx.delete(f"{API}/api/v1/groups/4").mock(return_value=httpx.Response(204))

    outcome = await call("wishlist_delete_group", {"group_id": 4})

    assert route.called
    assert outcome == {"deleted": True, "group_id": 4}


@respx.mock
async def test_the_share_switch_patches_my_settings_only(call):
    route = respx.patch(f"{API}/api/v1/groups/4/me").mock(
        return_value=ok({**GROUP, "share_private_details": True})
    )

    group = await call(
        "wishlist_update_my_group_settings",
        {"group_id": 4, "share_private_details": True},
    )

    assert json.loads(route.calls.last.request.content) == {"share_private_details": True}
    assert group["share_private_details"] is True


@respx.mock
async def test_an_organizer_with_members_is_told_to_hand_off_before_leaving(call):
    respx.post(f"{API}/api/v1/groups/4/leave").mock(
        return_value=err(
            409,
            "organizer_must_hand_off",
            "Hand the organizer role to someone else before you leave.",
        )
    )

    with pytest.raises(ToolError, match="Hand the organizer role"):
        await call("wishlist_leave_group", {"group_id": 4})


@respx.mock
async def test_removing_a_group_member_deletes_by_the_id_their_username_resolves_to(
    call,
):
    respx.get(f"{API}/api/v1/groups/4/members").mock(
        return_value=ok({"members": [MEMBER, BOB]})
    )
    delete = respx.delete(f"{API}/api/v1/groups/4/members/2").mock(
        return_value=httpx.Response(204)
    )

    outcome = await call(
        "wishlist_remove_group_member", {"group_id": 4, "username": "bob"}
    )

    assert delete.called
    assert outcome == {"removed": True, "group_id": 4, "username": "bob"}


@respx.mock
async def test_removing_someone_outside_the_group_deletes_nothing(call):
    respx.get(f"{API}/api/v1/groups/4/members").mock(
        return_value=ok({"members": [MEMBER, BOB]})
    )
    delete = respx.route(method="DELETE").mock(return_value=httpx.Response(204))

    with pytest.raises(ToolError, match="not in this group"):
        await call("wishlist_remove_group_member", {"group_id": 4, "username": "zed"})

    assert not delete.called


@respx.mock
async def test_handing_off_sends_the_new_organizers_id(call):
    respx.get(f"{API}/api/v1/groups/4/members").mock(
        return_value=ok({"members": [MEMBER, BOB]})
    )
    route = respx.post(f"{API}/api/v1/groups/4/organizer").mock(
        return_value=ok({**GROUP, "my_role": "member"})
    )

    group = await call(
        "wishlist_hand_off_group_organizer", {"group_id": 4, "username": "bob"}
    )

    assert json.loads(route.calls.last.request.content) == {"user_id": 2}
    assert group["my_role"] == "member"


@respx.mock
async def test_sent_invites_come_with_todays_allowance(call):
    respx.get(f"{API}/api/v1/groups/4/invites").mock(
        return_value=ok({"invites": [SENT_INVITE]})
    )
    respx.get(f"{API}/api/v1/groups/invite-allowance").mock(return_value=ok(ALLOWANCE))

    result = await call("wishlist_list_group_sent_invites", {"group_id": 4})

    assert [i["id"] for i in result["invites"]] == [9]
    assert "group_id" not in result["invites"][0]
    assert result["allowance"] == ALLOWANCE


@respx.mock
async def test_inviting_to_a_group_reports_each_addresss_outcome(call):
    route = respx.post(f"{API}/api/v1/groups/4/invites").mock(
        return_value=httpx.Response(
            201,
            json={
                "data": {
                    "results": [
                        {"email": "carol@example.com", "outcome": "sent"},
                        {"email": "bob@example.com", "outcome": "already_member"},
                    ],
                    "allowance": ALLOWANCE,
                }
            },
        )
    )

    result = await call(
        "wishlist_invite_to_group",
        {"group_id": 4, "emails": [" carol@example.com ", "bob@example.com", " "]},
    )

    assert json.loads(route.calls.last.request.content) == {
        "emails": ["carol@example.com", "bob@example.com"]
    }
    assert [r["outcome"] for r in result["results"]] == ["sent", "already_member"]
    assert result["allowance"]["remaining_today"] == 28


async def test_more_than_thirty_addresses_are_refused_before_any_email(call):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.route()
        with pytest.raises(ToolError, match="at most 30"):
            await call(
                "wishlist_invite_to_group",
                {"group_id": 4, "emails": [f"p{n}@example.com" for n in range(31)]},
            )
        with pytest.raises(ToolError, match="at least one"):
            await call("wishlist_invite_to_group", {"group_id": 4, "emails": []})
    assert not route.called


@respx.mock
async def test_resending_and_cancelling_address_one_invite(call):
    resend = respx.post(f"{API}/api/v1/groups/4/invites/9/resend").mock(
        return_value=ok(SENT_INVITE)
    )
    cancel = respx.delete(f"{API}/api/v1/groups/4/invites/9").mock(
        return_value=httpx.Response(204)
    )

    invite = await call("wishlist_resend_group_invite", {"group_id": 4, "invite_id": 9})
    outcome = await call("wishlist_cancel_group_invite", {"group_id": 4, "invite_id": 9})

    assert resend.called and cancel.called
    assert invite["status"] == "pending"
    assert outcome == {"cancelled": True, "invite_id": 9}


@respx.mock
async def test_a_member_calling_an_organizer_tool_gets_the_apis_refusal(call):
    respx.post(f"{API}/api/v1/groups/4/events").mock(
        return_value=err(403, "organizer_only", "Only the organizer can do that.")
    )

    with pytest.raises(ToolError, match="Only the organizer"):
        await call(
            "wishlist_add_group_event",
            {"group_id": 4, "name": "Gift swap", "date": "2026-12-19"},
        )


@respx.mock
async def test_adding_an_event_sends_an_all_day_time_as_null(call):
    route = respx.post(f"{API}/api/v1/groups/4/events").mock(
        return_value=httpx.Response(201, json={"data": EVENT})
    )

    event = await call(
        "wishlist_add_group_event",
        {"group_id": 4, "name": "Gift swap", "date": "2026-12-19"},
    )

    assert json.loads(route.calls.last.request.content) == {
        "name": "Gift swap",
        "date": "2026-12-19",
        "time": None,
    }
    assert event["id"] == 3


@respx.mock
async def test_making_an_event_all_day_sends_only_a_null_time(call):
    route = respx.patch(f"{API}/api/v1/groups/4/events/3").mock(return_value=ok(EVENT))

    await call(
        "wishlist_update_group_event",
        {"group_id": 4, "event_id": 3, "all_day": True},
    )

    assert json.loads(route.calls.last.request.content) == {"time": None}


@respx.mock
async def test_deleting_an_event_reports_the_id(call):
    route = respx.delete(f"{API}/api/v1/groups/4/events/3").mock(
        return_value=httpx.Response(204)
    )

    outcome = await call("wishlist_delete_group_event", {"group_id": 4, "event_id": 3})

    assert route.called
    assert outcome == {"deleted": True, "event_id": 3}


# --- item audience -----------------------------------------------------------


@respx.mock
async def test_adding_an_item_sends_the_audience_and_reads_it_back(call):
    audience = {"everyone": False, "circle": False, "group_ids": [4]}
    route = respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=ok(
            {"id": 9, "name": "Socks", "visibility": "circle_only", "audience": audience}
        )
    )

    result = await call(
        "wishlist_add_item", {"name": "Socks", "audience": {"group_ids": [4]}}
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent["audience"] == audience
    assert result["audience"] == audience
    assert result["visibility"] == "circle_only"


@respx.mock
async def test_updating_an_item_sends_only_the_audience_it_was_given(call):
    audience = {"everyone": False, "circle": True, "group_ids": [4, 5]}
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok(
            {"id": 7, "name": "Socks", "visibility": "circle_only", "audience": audience}
        )
    )

    result = await call("wishlist_update_item", {"item_id": 7, "audience": audience})

    assert json.loads(route.calls.last.request.content) == {"audience": audience}
    assert result["audience"] == audience


@respx.mock
async def test_an_update_without_audience_sends_none(call):
    """Leaving audience out must not send a null that resets who sees the item."""
    route = respx.patch(f"{API}/api/v1/wishlists/mine/items/7").mock(
        return_value=ok({"id": 7, "name": "Socks", "visibility": "circle_only"})
    )

    await call("wishlist_update_item", {"item_id": 7, "visibility": "circle_only"})

    assert json.loads(route.calls.last.request.content) == {"visibility": "circle_only"}


@respx.mock
async def test_an_invalid_audience_is_refused_by_the_api_in_its_own_words(call):
    respx.post(f"{API}/api/v1/wishlists/mine/items").mock(
        return_value=err(
            422, "invalid_audience", "You can only share items with your own groups."
        )
    )

    with pytest.raises(ToolError) as excinfo:
        await call(
            "wishlist_add_item", {"name": "Socks", "audience": {"group_ids": [99]}}
        )

    assert "your own groups" in str(excinfo.value)


@respx.mock
async def test_my_wishlist_items_carry_their_audience(call):
    audience = {"everyone": True, "circle": False, "group_ids": []}
    respx.get(f"{API}/api/v1/wishlists/mine").mock(
        return_value=ok(
            {
                "items": [
                    {
                        "id": 1,
                        "name": "Lamp",
                        "visibility": "public",
                        "audience": audience,
                    }
                ]
            }
        )
    )

    items = await call("wishlist_get_my_wishlist")

    assert items[0]["audience"] == audience


@respx.mock
async def test_size_notes_reach_the_api_and_an_empty_one_clears(call):
    route = respx.patch(f"{API}/api/v1/profiles/me").mock(
        return_value=ok({"username": "me", "visibility": {}})
    )

    await call(
        "wishlist_update_my_profile",
        {"shirt_size": "XL", "shirt_size_note": "L/XL", "ring_size_note": ""},
    )

    sent = json.loads(route.calls.last.request.content)
    assert sent == {"shirt_size": "XL", "shirt_size_note": "L/XL", "ring_size_note": ""}


@respx.mock
async def test_the_gift_guide_carries_each_size_note(call):
    respx.get(f"{API}/api/v1/profiles/sarah").mock(
        return_value=ok(
            {
                "username": "sarah",
                "shoe_size": "EU 43",
                "shoe_size_note": "42-43",
                "hidden_from_you": [],
                "in_your_circle": True,
            }
        )
    )
    respx.get(f"{API}/api/v1/wishlists/sarah").mock(return_value=ok({"items": []}))

    guide = await call("wishlist_get_gift_guide", {"username": "sarah"})

    assert guide["profile"]["shoe_size"] == "EU 43"
    assert guide["profile"]["shoe_size_note"] == "42-43"
