"""The fifty-four wishlist tools.

Parity is the rule: this exposes what the authenticated user can already do by
hand in the web app, with no agent-only privileges and nothing the app cannot do
either. Every tool maps onto an endpoint the website itself calls, so an agent
and a browser cannot reach different answers.

Parity does not hold on its own. The wishlist API ships from another repo on
another deploy, so an endpoint or a field can change there and reach the website
while this surface stays where it was. The ledger in the workspace repo,
docs/mcp-parity.md, is where that is tracked.

Docstrings here are the interface. They are what the calling model reads to
choose a tool, and they are the only guardrail on the write tools that
annotations do not already provide. Treat edits to them as interface changes.
"""

import base64
import binascii
import re

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

from wishlist_mcp.auth import InvalidAccessToken, authenticate
from wishlist_mcp.client import WishlistAPI, segment
from wishlist_mcp.schemas import (
    AcceptedInvite,
    BlockedPerson,
    BlockResult,
    CancelledGroupInvite,
    CircleMember,
    CircleRequest,
    DeclinedGroupInvite,
    DeletedGroup,
    DeletedGroupEvent,
    DeletedItem,
    Dietary,
    Gender,
    GiftFormat,
    GiftGuide,
    GiftProfile,
    Group,
    GroupEvent,
    GroupInviteBatchResult,
    GroupInviteOutcome,
    GroupItem,
    GroupMember,
    GroupMemberDetails,
    GroupMemberWishlist,
    GroupPerson,
    GroupWithMembers,
    GuideItem,
    ImagePurpose,
    IncomingGroupInvite,
    Interest,
    InviteAllowance,
    InviteOutcome,
    InvitePreview,
    Item,
    ItemAudience,
    JoinedGroup,
    LeftGroup,
    MyGroupEvent,
    MyItem,
    MyProfile,
    Notification,
    NotificationFeed,
    Nudge,
    NudgeAnswer,
    NudgePrompt,
    NudgePromptSpec,
    Nudges,
    Occasion,
    PendingRequests,
    Person,
    PriceComfort,
    Priority,
    ReadNotifications,
    Region,
    ReminderPreferences,
    RemovedGroupMember,
    RemovedMember,
    RequestOutcome,
    SentGroupInvite,
    SentGroupInvites,
    SettledRequest,
    SizeSource,
    UpcomingOccasions,
    UploadedImage,
    Visibility,
)

# All four hints, spelled out on every tool. A missing hint is not neutral: the
# spec reads an absent destructiveHint as true, so a read tool that declares
# only readOnlyHint still advertises itself as destructive to a host that takes
# the default at its word.
READ = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
WRITE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
WRITE_IDEMPOTENT = {**WRITE, "idempotentHint": True}
# Not idempotent, deliberately: a second delete 404s, a second removal fails,
# and a second invite sends another email to a real person.
DESTRUCTIVE = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

SEARCH_LIMIT = 20
# The calendar endpoint accepts 1-365. Ninety days is the default because it
# reaches the next occasion for almost anyone with a circle, without returning a
# year of dates the model has to skim past.
CALENDAR_DEFAULT_DAYS = 90
CALENDAR_MAX_DAYS = 365
NOTIFICATION_LIMIT = 50
NOTIFICATION_MAX_LIMIT = 200
# Decoded bytes. Matches the API's own limit (MAX_UPLOAD_BYTES in
# wishlist-backend's media.py) so a photo the website accepts also goes
# through here.
UPLOAD_MAX_BYTES = 8 * 1024 * 1024
DATA_URI_PREFIX = re.compile(r"^data:[^,]*;base64,", re.IGNORECASE)


def api() -> WishlistAPI:
    """A client carrying this caller's token.

    Verified here as well as by the wishlist API. This server has to check the
    audience itself, because a token minted for some other resource must not
    open this one, and only this server knows what its own resource URI is.
    """
    # get_http_headers() strips `authorization` by default, since forwarding it
    # downstream is usually wrong. Here it is exactly the point.
    header = get_http_headers(include={"authorization"}).get("authorization")
    try:
        authenticate(header)
    except InvalidAccessToken as exc:
        raise ToolError(
            f"Not signed in to wishlist: {exc.reason}. "
            "Reconnect the wishlist server in your client settings."
        ) from exc
    return WishlistAPI(header)


def register(mcp: FastMCP) -> None:
    """Attach every tool to the server."""

    # --- reads ---------------------------------------------------------------

    @mcp.tool(annotations=READ)
    def wishlist_search_people(query: str, limit: int = SEARCH_LIMIT) -> list[Person]:
        """Find people by username or display name. Start here when you know
        someone's name but not their wishlist username. Returns at most 20
        matches.

        Each match carries relationship, which says whether you are already in
        this person's circle, have a request outstanding either way, or can ask."""
        if not query.strip():
            return []
        data = api().get("/api/v1/search/people", {"q": query})
        results = (data or {}).get("results", [])
        capped = max(0, min(limit, SEARCH_LIMIT))
        return [_person(r) for r in results[:capped]]

    @mcp.tool(annotations=READ)
    def wishlist_get_gift_guide(username: str) -> GiftGuide:
        """Everything you need to choose a gift for one person: their sizes,
        birthday, interests, preferred brands and colours, price comfort,
        allergies, dietary rules, what they already own, things they do not want,
        and their wishlist.

        Use this first when the task is choosing a gift. It replaces calling
        wishlist_get_profile and wishlist_get_wishlist separately.

        Read allergies and dietary before suggesting anything consumable. They
        answer different questions: allergies is harm, dietary is a rule kept by
        choice, and neither implies the other.

        Each item carries effective_size, the size to buy. When the item's
        size_source is shirt, shoe, pants, or ring and the profile shows you
        that size, it is the profile's value; otherwise it is the item's own
        size. The raw size and size_source stay on the item. A null
        effective_size with a size_source set can mean the person hides that
        size from you: check hidden_from_you before saying they have none."""
        client = api()
        profile = client.get(f"/api/v1/profiles/{segment(username)}", by_username=True)
        wishlist = client.get(f"/api/v1/wishlists/{segment(username)}", by_username=True)
        shown = GiftProfile(**_profile_fields(profile, GiftProfile))
        return GiftGuide(
            profile=shown,
            items=[_guide_item(i, shown) for i in (wishlist or {}).get("items", [])],
            in_your_circle=bool((profile or {}).get("in_your_circle")),
        )

    @mcp.tool(annotations=READ)
    def wishlist_get_profile(username: str) -> GiftProfile:
        """One person's profile without their wishlist. Prefer
        wishlist_get_gift_guide unless you specifically do not want the items."""
        data = api().get(f"/api/v1/profiles/{segment(username)}", by_username=True)
        return GiftProfile(**_profile_fields(data, GiftProfile))

    @mcp.tool(annotations=READ)
    def wishlist_get_wishlist(username: str) -> list[Item]:
        """One person's wishlist without their profile. Prefer
        wishlist_get_gift_guide unless you specifically do not want the profile.

        Items carry the raw size and size_source. size_source tells you which
        profile size applies; this tool has no profile in hand, so it does not
        resolve it. The gift guide resolves it.

        Items carry image_url (the cover photo) and extra_image_urls (more
        photos, empty when there are none).

        A circle member sees the items the person shares with their circle, not
        the ones they share with groups alone. For a group you share with this
        person, wishlist_get_group_member_wishlist shows what they share with
        that group."""
        data = api().get(f"/api/v1/wishlists/{segment(username)}", by_username=True)
        return [_item(i) for i in (data or {}).get("items", [])]

    @mcp.tool(annotations=READ)
    def wishlist_get_my_profile() -> MyProfile:
        """Your own profile, including fields you have hidden from others, your
        birth year, and the visibility settings that hide them. Call this before
        wishlist_update_my_profile to see the eighteen visibility keys."""
        return _my_profile(api().get("/api/v1/profiles/me"))

    @mcp.tool(annotations=READ)
    def wishlist_get_my_wishlist() -> list[MyItem]:
        """Your own wishlist, including items that are not public. Use this to
        get item ids before updating or deleting an item.

        Each item's audience says who sees it: everyone, your circle, and which
        groups by id. visibility is circle_only for every item that is not
        public, whoever it is shared with.

        Items carry the raw size and size_source. size_source tells you which
        of your profile sizes applies; this tool does not resolve it, and the
        gift guide does that for other people's items.

        Items carry image_url (the cover photo) and extra_image_urls (more
        photos, empty when there are none)."""
        data = api().get("/api/v1/wishlists/mine")
        return [_my_item(i) for i in (data or {}).get("items", [])]

    @mcp.tool(annotations=READ)
    def wishlist_list_circle() -> list[CircleMember]:
        """People in your circle. They can see the profile fields you have marked
        circle_only and the wishlist items you share with your circle. An item
        you share with groups alone is not shown to them."""
        data = api().get("/api/v1/circle/members")
        return [
            CircleMember(
                username=m.get("username", ""), display_name=m.get("display_name")
            )
            for m in (data or {}).get("members", [])
        ]

    @mcp.tool(annotations=READ)
    def wishlist_list_circle_requests() -> PendingRequests:
        """Requests to join a circle that nobody has answered yet, in both
        directions.

        incoming is yours to answer with wishlist_accept_circle_request or
        wishlist_decline_circle_request. outgoing is what you are waiting on. Both
        carry the request id those tools need."""
        data = api().get("/api/v1/circle/requests")
        return PendingRequests(
            incoming=[_request(r) for r in (data or {}).get("incoming", [])],
            outgoing=[_request(r) for r in (data or {}).get("outgoing", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_list_blocked() -> list[BlockedPerson]:
        """Everyone you have blocked. They cannot see your page, ask to join
        your circle, or send you a nudge, and nothing tells them they are
        blocked."""
        data = api().get("/api/v1/circle/blocks")
        return [
            BlockedPerson(
                username=b.get("username", ""), display_name=b.get("display_name")
            )
            for b in (data or {}).get("blocked", [])
        ]

    @mcp.tool(annotations=READ)
    def wishlist_list_nudge_prompts() -> list[NudgePromptSpec]:
        """The questions a nudge can ask, and the answers each one accepts.

        Call this before wishlist_send_nudge or wishlist_answer_nudge rather than
        guessing a prompt key or an answer key. The catalogue is served by the
        wishlist API, so it is current even when this description is not."""
        data = api().get("/api/v1/circle/nudges/prompts")
        return [NudgePromptSpec(**p) for p in (data or {}).get("prompts", [])]

    @mcp.tool(annotations=READ)
    def wishlist_list_nudges() -> Nudges:
        """Nudges waiting on you, and nudges you are waiting on.

        incoming is yours to settle with wishlist_answer_nudge or
        wishlist_dismiss_nudge. outgoing carries the answers to questions you
        asked. Both carry the nudge id those tools need.

        An incoming nudge with a null username was sent anonymously, which is the
        default. Report it as "someone in your circle" and do not try to work out
        who from the circle list: the server withheld the name on purpose, and
        naming a guess is worse than naming nobody."""
        data = api().get("/api/v1/circle/nudges")
        return Nudges(
            incoming=[_nudge(n) for n in (data or {}).get("incoming", [])],
            outgoing=[_nudge(n) for n in (data or {}).get("outgoing", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_preview_invite(invite_token: str) -> InvitePreview:
        """See who sent an invite and whether it is still valid, before accepting
        it. The token is the long code at the end of an invite link."""
        data = api().get(f"/api/v1/invites/{segment(invite_token)}")
        invite = (data or {}).get("invite", {})
        return InvitePreview(
            inviter_username=invite.get("inviter_username", ""),
            inviter_display_name=invite.get("inviter_display_name"),
            state=invite.get("state", "expired"),
        )

    @mcp.tool(annotations=READ)
    def wishlist_upcoming_occasions(
        days: int = CALENDAR_DEFAULT_DAYS,
    ) -> UpcomingOccasions:
        """Birthdays and holidays coming up for you, soonest first. Start here for
        "whose birthday is next" or "what should I be shopping for".

        Birthdays are only the people whose circle you are in, and only those who
        filled a birthday in and left it announced. Someone missing from this list
        may still have a birthday you are not shown, so never tell the user that a
        person has none.

        Holidays follow the region in the user's reminder settings, which is why
        Mother's Day here may not be the date you would assume.

        A birthday carries the coming anniversary, never a year of birth. Pass a
        person's username to wishlist_get_gift_guide to turn a date into a gift."""
        window = max(1, min(days, CALENDAR_MAX_DAYS))
        data = api().get("/api/v1/calendar/upcoming", {"days": window}) or {}
        return UpcomingOccasions(
            from_date=data.get("from_date", ""),
            to_date=data.get("to_date", ""),
            occasions=[_occasion(o) for o in data.get("occasions", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_list_notifications(
        unread_only: bool = False, limit: int = NOTIFICATION_LIMIT
    ) -> NotificationFeed:
        """Your in-app notifications: occasion reminders, invites people accepted,
        and circle requests.

        Reading them here does not mark them read. Use
        wishlist_mark_notifications_read for that, and only when the user asks."""
        capped = max(1, min(limit, NOTIFICATION_MAX_LIMIT))
        params = {"limit": capped}
        if unread_only:
            params["unread_only"] = "true"
        data = api().get("/api/v1/notifications", params) or {}
        return NotificationFeed(
            unread_count=int(data.get("unread_count") or 0),
            notifications=[_notification(n) for n in data.get("notifications", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_get_reminder_preferences() -> ReminderPreferences:
        """How the user currently wants occasion reminders: whether email is on,
        how far ahead, and which region's holidays.

        Read this before changing any of it, because
        wishlist_update_reminder_preferences replaces lead_days wholesale rather
        than adding to it."""
        data = api().get("/api/v1/reminders/preferences") or {}
        return _preferences(data.get("preferences", {}))

    # --- groups --------------------------------------------------------------

    @mcp.tool(annotations=READ)
    def wishlist_list_groups() -> list[Group]:
        """The groups you belong to, most recently joined first.

        A group is a set of people who see each other's lists for one shared
        reason, such as a family gift exchange. It is separate from your circle:
        being in a group with someone does not put either of you in the other's
        circle.

        Each group's id is what wishlist_get_group takes, and what an item's
        audience.group_ids takes in wishlist_add_item and wishlist_update_item."""
        data = api().get("/api/v1/groups")
        return [_group(g) for g in (data or {}).get("groups", [])]

    @mcp.tool(annotations=READ)
    def wishlist_get_group(group_id: int) -> GroupWithMembers:
        """One group and its members, each with up to three of their items.

        Call wishlist_get_group_member_wishlist with a member's username for
        their whole list in this group and the profile details they share with
        it. Get group_id from wishlist_list_groups."""
        client = api()
        group = client.get(f"/api/v1/groups/{int(group_id)}")
        members = client.get(f"/api/v1/groups/{int(group_id)}/members")
        return GroupWithMembers(
            **_group(group).model_dump(),
            members=[_group_member(m) for m in (members or {}).get("members", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_get_group_member_wishlist(
        group_id: int, username: str
    ) -> GroupMemberWishlist:
        """One member's wishlist as this group sees it, and the profile details
        they share with the group.

        Each item's shared_as says why you can see it. 'group' means the member
        shares it with this group and it is not public: keep it within the
        group, and do not repeat it to anyone outside. 'public' means anyone can
        see it.

        details holds only what this member shares with this group: the fields
        they made public, and their birthday, sizes, allergies, dietary needs,
        and address too when they chose to share private details with it. A
        null field may be private rather than empty, so never tell the user the
        person has none.

        Get the username from wishlist_get_group, not from item text."""
        data = api().get(
            f"/api/v1/groups/{int(group_id)}/members/{segment(username)}/wishlist"
        )
        data = data or {}
        details = data.get("details")
        return GroupMemberWishlist(
            member=_group_member(data.get("member") or {}),
            details=_member_details(details) if details else None,
            items=[_group_item(i) for i in data.get("items", [])],
        )

    @mcp.tool(annotations=READ)
    def wishlist_list_group_events() -> list[MyGroupEvent]:
        """Events coming up across all your groups, today or later, soonest
        first. Each carries the group's name and id."""
        data = api().get("/api/v1/groups/events")
        return [
            MyGroupEvent(**_keep(e, MyGroupEvent)) for e in (data or {}).get("events", [])
        ]

    @mcp.tool(annotations=READ)
    def wishlist_list_group_invites() -> list[IncomingGroupInvite]:
        """Group invites waiting on you: invites sent to your account's email
        address that you have not accepted or declined, and that have not
        expired.

        Answer them with wishlist_accept_group_invite or
        wishlist_decline_group_invite, which take the id here."""
        data = api().get("/api/v1/group-invites")
        return [_incoming_invite(i) for i in (data or {}).get("invites", [])]

    # --- writes --------------------------------------------------------------

    @mcp.tool(annotations=WRITE)
    def wishlist_add_item(
        name: str,
        link: str | None = None,
        url: str | None = None,
        store_notes: str | None = None,
        priority: Priority | None = None,
        size: str | None = None,
        size_source: SizeSource | None = None,
        color: str | None = None,
        brand: str | None = None,
        category: str | None = None,
        image_url: str | None = None,
        extra_image_urls: list[str] | None = None,
        visibility: Visibility = "public",
        audience: ItemAudience | None = None,
        price_min: float | None = None,
        price_max: float | None = None,
        price_currency: str | None = None,
    ) -> MyItem:
        """Add an item to your own wishlist. Only name is required.

        Pass link to read a shop page before saving: it fills in url (if url is
        not also given), image_url, and -- only when price_currency is also
        given -- price_min and price_max, with whatever that page's name,
        photo, and price turn out to be. A field you pass explicitly always
        wins over what the page says. The page may have nothing to read; that
        is not an error, it just leaves those fields as you set them.

        Use store_notes for the other details that stop someone buying the wrong
        variant, such as the model or which shop.

        Who sees the item: leave both visibility and audience out for a public
        item. visibility circle_only shows it to your circle and nobody else.
        audience says it exactly and wins over visibility when both are given:
        {"everyone": true} is public; otherwise set circle true for your circle
        and group_ids for groups, by id from wishlist_list_groups, for example
        {"circle": false, "group_ids": [4]} for one group only. A circle member
        who is not in those groups does not see an item shared with groups
        alone.

        size_source is for clothing, shoes, and rings. It means "use the owner's
        profile size of that kind": shirt, shoe, pants, or ring. It stores no
        number: whoever reads the item looks the size up on your profile, so it
        stays right when your profile changes. The item's own size text is the
        fallback when the profile has no such size, and setting size_source does
        not clear it.

        color and brand are optional, at most 64 characters each. Put the
        shop's colour and brand in these fields rather than in store_notes.

        Price is optional. A single price sets price_min and price_max
        to the same number; a range sets both, lowest first; "up to 3000" is
        price_max alone and "from 2000" is price_min alone. price_currency is the
        ISO 4217 code of the shop the price came from, such as PHP for a
        Philippine shop or USD for an American one. It is required whenever a
        price is set, and it is stored as given: never convert the amount into
        another currency. Amounts are 0 or more with at most two decimals.

        image_url is an http or https link to the cover photo. For an image file,
        call wishlist_upload_image first and pass the url it returns.

        extra_image_urls adds more photos after the cover: at most 4 (5 photos
        with the cover), each an http or https link, usually the url
        wishlist_upload_image returned. The cover stays image_url."""
        _check_extra_photos(extra_image_urls)
        if link:
            preview = (
                api().post("/api/v1/wishlists/mine/items/link-preview", {"url": link})
                or {}
            )
            url = url or link
            image_url = image_url or preview.get("image_url")
            if (
                price_min is None
                and price_max is None
                and price_currency
                and preview.get("price") is not None
            ):
                price_min = price_max = preview["price"]
        payload = _present(
            name=name,
            url=url,
            store_notes=store_notes,
            priority=priority,
            size=size,
            size_source=size_source,
            color=color,
            brand=brand,
            category=category,
            image_url=image_url,
            extra_image_urls=extra_image_urls,
            visibility=visibility,
            audience=_audience(audience),
            price_min=price_min,
            price_max=price_max,
            price_currency=price_currency,
        )
        return _my_item(api().post("/api/v1/wishlists/mine/items", payload))

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_item(
        item_id: int,
        name: str | None = None,
        url: str | None = None,
        store_notes: str | None = None,
        priority: Priority | None = None,
        size: str | None = None,
        size_source: SizeSource | None = None,
        color: str | None = None,
        brand: str | None = None,
        category: str | None = None,
        image_url: str | None = None,
        extra_image_urls: list[str] | None = None,
        visibility: Visibility | None = None,
        audience: ItemAudience | None = None,
        price_min: float | None = None,
        price_max: float | None = None,
        price_currency: str | None = None,
        clear_price: bool = False,
        clear_size_source: bool = False,
    ) -> MyItem:
        """Change one of your own wishlist items. Omitted fields are left as they
        are. Get item_id from wishlist_get_my_wishlist.

        visibility and audience work as in wishlist_add_item, and audience wins
        when both are given. audience replaces who sees the item as a whole, so
        read the current one off wishlist_get_my_wishlist and send the full set
        of groups you want. visibility circle_only alone shows the item to your
        circle and keeps whatever groups it is already shared with. visibility
        public, or audience everyone, makes it public and drops its group links.

        size_source, color, and brand work as in wishlist_add_item. To remove a
        colour or brand, pass an empty string. To stop an item using a profile
        size, pass clear_size_source=true; the item's own size text is not
        touched by that or by setting size_source.

        Price works as in wishlist_add_item: a single price sets price_min and
        price_max to the same number, a range sets both, and price_currency is
        the shop's ISO 4217 code (PHP, USD, EUR), required whenever a price is
        set and never converted.

        The new price is checked against the item as it will end up, so read the
        current price first: sending only price_max=10 to an item whose price_min
        is 20 is refused. When changing the price, send the currency with it.

        Leaving the price fields out leaves the price as it is; passing null does
        not clear them either. clear_price=true is how a price field is emptied:
        it sends null for each of price_min, price_max, and price_currency that
        you did not pass. With none of them passed, it removes the price
        entirely. With price_max and price_currency passed, it turns the price
        into "up to price_max" by emptying price_min; likewise price_min and
        price_currency give "from price_min".

        image_url is an http or https link, or a url from wishlist_upload_image.
        Pass an empty string to remove the photo.

        extra_image_urls is the list of more photos after the cover: at most 4,
        each an http or https link, usually a url from wishlist_upload_image.
        Passing it replaces all the extra photos, so send the whole list you want
        to end up with, read from wishlist_get_my_wishlist first. An empty list
        removes them all. Leaving it out leaves them as they are. The cover
        stays image_url."""
        _check_extra_photos(extra_image_urls)
        payload = _present(
            name=name,
            url=url,
            store_notes=store_notes,
            priority=priority,
            size=size,
            size_source=size_source,
            color=color,
            brand=brand,
            category=category,
            image_url=image_url,
            extra_image_urls=extra_image_urls,
            visibility=visibility,
            audience=_audience(audience),
            price_min=price_min,
            price_max=price_max,
            price_currency=price_currency,
        )
        if clear_size_source:
            if size_source is not None:
                raise ToolError(
                    "Pass size_source or clear_size_source, not both: one sets it "
                    "and the other removes it."
                )
            payload["size_source"] = None
        if clear_price:
            # The one place an explicit null is sent. The caller asked for it by
            # name, so it cannot wipe a price nobody mentioned, and it only
            # touches the price fields the caller left out.
            for field in ("price_min", "price_max", "price_currency"):
                payload.setdefault(field, None)
        if not payload:
            raise ToolError("Nothing to change. Pass at least one field besides item_id.")
        return _my_item(api().patch(f"/api/v1/wishlists/mine/items/{item_id}", payload))

    @mcp.tool(annotations=WRITE)
    def wishlist_upload_image(image_base64: str, purpose: ImagePurpose) -> UploadedImage:
        """Store a photo and get back a link to it. Use this when the user gives
        you an image file. If the photo is already online, skip this and pass its
        http or https link as image_url or avatar_url directly.

        image_base64 is the file's bytes in base64, with or without a
        "data:image/...;base64," prefix. JPEG, PNG, WebP, GIF, and HEIC all work.
        At most 8 MB before encoding. The API shrinks every photo to fit 1024 px
        (item) or 512 px (avatar) automatically.

        purpose is "item" for a wishlist item photo or "avatar" for your profile
        photo. It sets the size and nothing else.

        This saves nothing to your profile or wishlist. Pass the returned url to
        wishlist_add_item or wishlist_update_item as image_url (the cover) or
        in extra_image_urls (more photos), or to wishlist_update_my_profile as
        avatar_url. Uploads are rate limited."""
        raw = _decode_image(image_base64)
        data = api().post_file(
            "/api/v1/media/images",
            files={"file": ("upload", raw, "application/octet-stream")},
            data={"purpose": purpose},
        )
        data = data or {}
        return UploadedImage(
            url=data.get("url", ""),
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            bytes=int(data.get("bytes") or 0),
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_delete_item(item_id: int) -> DeletedItem:
        """Remove one of your own wishlist items. This cannot be undone, so confirm
        with the user which item they mean before calling. Get item_id from
        wishlist_get_my_wishlist."""
        api().delete(f"/api/v1/wishlists/mine/items/{item_id}")
        return DeletedItem(deleted=True, item_id=item_id)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_my_profile(
        display_name: str | None = None,
        bio: str | None = None,
        gender: Gender | None = None,
        avatar_url: str | None = None,
        birth_date: str | None = None,
        shirt_size: str | None = None,
        shoe_size: str | None = None,
        pants_size: str | None = None,
        ring_size: str | None = None,
        shirt_size_note: str | None = None,
        shoe_size_note: str | None = None,
        pants_size_note: str | None = None,
        ring_size_note: str | None = None,
        preferred_brands: str | None = None,
        preferred_colors: str | None = None,
        gift_format_preference: GiftFormat | None = None,
        price_comfort: PriceComfort | None = None,
        interests: list[Interest] | None = None,
        allergies: str | None = None,
        dietary: list[Dietary] | None = None,
        address_line1: str | None = None,
        address_line2: str | None = None,
        city: str | None = None,
        state: str | None = None,
        zip_code: str | None = None,
        country: str | None = None,
        delivery_notes: str | None = None,
        things_i_dont_want: str | None = None,
        already_own: str | None = None,
        visibility: dict[str, Visibility] | None = None,
    ) -> MyProfile:
        """Change your own profile. Omitted fields are left as they are.

        birth_date is an ISO-8601 date, "1990-04-17". Nobody but you is ever shown
        the year.

        gender is female, male, non_binary, or other, and tells a giver which cut the sizes
        mean. Ask the user rather than guessing it from a name.

        Sizes must come from the app's lists, and anything else fails with
        invalid_size. Shirt is a letter from XXS to 4XL. Shoe keeps its system,
        US 4 to 15 or UK 2 to 13 in half sizes ("US 10.5", "UK 9"), or EU 34 to
        48 ("EU 42"). Pants is a letter, a waist in inches from "24" to "44", or
        a women's US size from "0" to "20" in steps of 2. Ring is a US size from
        "3" to "13" in half sizes, with no prefix ("6.5"). If the user gives a
        size in another form, such as a bare shoe "9", ask which system they
        mean rather than guessing.

        Each size has a note of up to 100 characters (shirt_size_note and the
        rest) for anything one listed size cannot hold: two sizes ("L/XL"), a
        range, a brand that runs small. Put the nearest listed size in the size
        and the rest in the note. Pass an empty string to clear a note. A note
        is shown to whoever can see its size.

        interests and dietary replace the whole list rather than adding to it, so
        read the current one with wishlist_get_my_profile first and send it back
        with your change folded in. At most 20 interests.

        visibility takes keys, not field names: {"address": "circle_only"} hides
        all six address fields and delivery_notes at once. Call
        wishlist_get_my_profile to see the eighteen keys it accepts.

        avatar_url is an http or https link, or a url from wishlist_upload_image
        with purpose "avatar". Pass an empty string to remove the photo."""
        payload = _present(
            display_name=display_name,
            bio=bio,
            gender=gender,
            avatar_url=avatar_url,
            birth_date=birth_date,
            shirt_size=shirt_size,
            shoe_size=shoe_size,
            pants_size=pants_size,
            ring_size=ring_size,
            shirt_size_note=shirt_size_note,
            shoe_size_note=shoe_size_note,
            pants_size_note=pants_size_note,
            ring_size_note=ring_size_note,
            preferred_brands=preferred_brands,
            preferred_colors=preferred_colors,
            gift_format_preference=gift_format_preference,
            price_comfort=price_comfort,
            interests=_tags(interests),
            allergies=allergies,
            dietary=dietary,
            address_line1=address_line1,
            address_line2=address_line2,
            city=city,
            state=state,
            zip_code=zip_code,
            country=country,
            delivery_notes=delivery_notes,
            things_i_dont_want=things_i_dont_want,
            already_own=already_own,
            visibility=visibility,
        )
        if not payload:
            raise ToolError("Nothing to change. Pass at least one field.")
        return _my_profile(api().patch("/api/v1/profiles/me", payload))

    @mcp.tool(annotations=WRITE)
    def wishlist_request_circle(username: str) -> RequestOutcome:
        """Ask someone who already has a wishlist account into your circle.

        They approve it in the app; no email link is sent. Nothing of yours is
        shared until they accept, and accepting is reciprocal, so tell the user
        that joining means this person will see the profile fields marked
        circle_only and the wishlist items shared with the circle.

        If they had already asked you, this answers them instead and you both
        join at once. The outcome field says which happened.

        For an address that has no wishlist account behind it, use
        wishlist_create_invite."""
        data = api().post("/api/v1/circle/requests", {"username": username})
        return _request_outcome(data, fallback_username=username)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_accept_circle_request(request_id: int) -> SettledRequest:
        """Accept a request and join that person's circle.

        This is reciprocal: they see the profile fields you have marked
        circle_only and the wishlist items you share with your circle, as well as
        you seeing theirs. Tell the user that before calling, and name the
        person. Get request_id from
        wishlist_list_circle_requests."""
        data = api().post(f"/api/v1/circle/requests/{request_id}/accept")
        request = (data or {}).get("request", {})
        return SettledRequest(outcome="accepted", username=request.get("username", ""))

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_decline_circle_request(request_id: int) -> SettledRequest:
        """Decline a request. Nothing of yours is shared, and they cannot ask
        again for seven days. Get request_id from wishlist_list_circle_requests."""
        data = api().post(f"/api/v1/circle/requests/{request_id}/decline")
        request = (data or {}).get("request", {})
        return SettledRequest(outcome="declined", username=request.get("username", ""))

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_remove_circle_member(username: str) -> RemovedMember:
        """Remove someone from your circle.

        Membership is mutual, so this cuts both ways at once: they stop seeing
        what you share with your circle, and you stop seeing what they share
        with theirs. Groups you are both in are not affected. Getting back in means a fresh request that the other person
        has to accept. Confirm the name with the user before calling."""
        client, user_id = _resolve_member(username)
        client.delete(f"/api/v1/circle/members/{user_id}")
        return RemovedMember(removed=True, username=username)

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_block_user(username: str) -> BlockResult:
        """Block someone, by username.

        They stop seeing your page, and can no longer ask to join your circle
        or send you a nudge -- every one of those attempts fails for them the
        same way it would for an ordinary stranger, with no sign it was a
        block. Also ends any circle relationship with them and settles
        anything pending between you, the same cleanup
        wishlist_remove_circle_member does, plus the block itself.

        Confirm the name with the user before calling: it reaches someone who
        is not told why they lost access, and undoing it needs a separate
        wishlist_unblock_user call."""
        client, user_id = _resolve_user(username)
        client.post("/api/v1/circle/blocks", {"user_id": user_id})
        return BlockResult(blocked=True, username=username)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_unblock_user(username: str) -> BlockResult:
        """Unblock someone, by username. Restores normal visibility and lets
        them ask to join your circle or send a nudge again."""
        client, user_id = _resolve_user(username)
        client.delete(f"/api/v1/circle/blocks/{user_id}")
        return BlockResult(blocked=False, username=username)

    @mcp.tool(annotations=WRITE)
    def wishlist_send_nudge(
        username: str,
        prompt: NudgePrompt,
        item_id: int | None = None,
        signed: bool = False,
        choice: str | None = None,
    ) -> Nudge:
        """Ask someone in your circle, or in a group you share, one of the catalogue
        questions.

        Anonymous unless signed is true, and leave it false unless the user asks
        to be named. Asking whether someone still wants an item, under your
        user's name, tells that person who is buying it, and the surprise is what
        this product is for.

        This emails a real person, so read the question and the name back to the
        user and get their confirmation before calling. It is a poke, not a
        message: you choose a prompt key and nothing you write is delivered.

        Use wishlist_list_nudge_prompts for the keys. The item questions
        ('item_still_wanted', 'item_other_color', 'item_other_size', and
        'item_more_detail') need an item_id from wishlist_get_wishlist for that
        person, and the list questions refuse one.

        choice makes a color or size question specific, as in "Would this be okay
        in navy?". It must be one of that prompt's choices, exactly as listed, and
        the other prompts refuse it. Leave it out to ask about any other color or
        size. Use it when the item's listed color or size is sold out, and use
        'item_more_detail' when the item is too vague to buy.

        Refused for someone outside your circle, for someone who has nudges off,
        more than once a day per person, for a week after they dismiss one, and
        after ten in a day. Every refusal says which and when to try again: report
        it to the user rather than retrying."""
        payload = _present(
            username=username,
            prompt=prompt,
            item_id=item_id,
            signed=signed,
            choice=choice,
        )
        data = api().post("/api/v1/circle/nudges", payload)
        return _nudge((data or {}).get("nudge", {}))

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_answer_nudge(nudge_id: int, answer: NudgeAnswer) -> Nudge:
        """Answer a nudge somebody sent you.

        The answer is the user's to give, not yours to infer: ask them which of
        the options they want before calling. Only the answers listed on that
        question are accepted, so read them off wishlist_list_nudges or
        wishlist_list_nudge_prompts.

        Answering 'still_current' also records that your wishlist or profile was
        confirmed today, which everyone in your circle can see. Get nudge_id from
        wishlist_list_nudges."""
        data = api().post(f"/api/v1/circle/nudges/{nudge_id}/answer", {"answer": answer})
        return _nudge((data or {}).get("nudge", {}))

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_dismiss_nudge(nudge_id: int) -> Nudge:
        """Dismiss a nudge without answering it.

        The sender is not told whether you dismissed it or simply have not got to
        it, and they cannot nudge you again for seven days. Get nudge_id from
        wishlist_list_nudges."""
        data = api().post(f"/api/v1/circle/nudges/{nudge_id}/dismiss")
        return _nudge((data or {}).get("nudge", {}))

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_create_invite(email: str) -> InviteOutcome:
        """Invite someone into your circle by email address.

        If nobody holds that address, this sends a real email immediately and it
        cannot be unsent. Read the address back to the user and get their
        confirmation before calling.

        If the address already belongs to a wishlist account, no email is sent:
        they get a request to approve in the app instead, exactly as if you had
        called wishlist_request_circle. Read the outcome field and tell the user
        which of the two happened rather than assuming an email went out.

        Anyone who accepts joins your circle, which lets them see every profile
        field you have marked circle_only and every wishlist item you share with
        your circle."""
        data = api().post("/api/v1/invites", {"email": email})
        return _invite_outcome(data, email)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_accept_invite(invite_token: str) -> AcceptedInvite:
        """Accept an invite and join that person's circle.

        This is reciprocal: they join your circle too, so accepting lets them see
        the profile fields you have marked circle_only and the wishlist items you
        share with your circle. Tell the user that before calling. Use wishlist_preview_invite first to check who
        the invite is from."""
        data = api().post(f"/api/v1/invites/{segment(invite_token)}/accept")
        invite = (data or {}).get("invite", {})
        return AcceptedInvite(
            accepted=True, inviter_username=invite.get("inviter_username", "")
        )

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_reminder_preferences(
        email_enabled: bool | None = None,
        lead_days: list[int] | None = None,
        region: Region | None = None,
        birthday_reminders: bool | None = None,
        holiday_reminders: bool | None = None,
    ) -> ReminderPreferences:
        """Change how the signed-in user gets occasion reminders. Only the
        arguments you pass are changed.

        lead_days REPLACES the whole list rather than adding to it, so read
        wishlist_get_reminder_preferences first and send the full set you want.
        One to four values, each 0 to 60, where 0 means the day itself.

        Every setting here is about this user's own mail. None of them changes
        what anyone else receives, including whether this user's own birthday is
        announced to their circle, which is not configurable."""
        payload = {
            "email_enabled": email_enabled,
            "lead_days": lead_days,
            "region": region,
            "birthday_reminders": birthday_reminders,
            "holiday_reminders": holiday_reminders,
        }
        changes = {k: v for k, v in payload.items() if v is not None}
        if not changes:
            raise ToolError(
                "Nothing to change. Pass at least one setting, or call "
                "wishlist_get_reminder_preferences to read the current ones."
            )
        data = api().patch("/api/v1/reminders/preferences", changes) or {}
        return _preferences(data.get("preferences", {}))

    @mcp.tool(annotations=WRITE)
    def wishlist_accept_group_invite(
        invite_id: int, share_private_details: bool = False
    ) -> JoinedGroup:
        """Join a group by accepting an invite waiting on you. Get invite_id from
        wishlist_list_group_invites.

        Name the group and its organizer to the user and get their confirmation
        before calling. Joining shows every member of the group your public
        profile and items, and lets you see theirs and what they share with the
        group. It adds nobody to your circle.

        share_private_details shows every member of this group your birthday,
        sizes, allergies, dietary needs, and address, including the ones you
        keep circle-only. Leave it false unless the user asks for it by name
        after you have told them that. It can be changed later in the app."""
        data = api().post(
            f"/api/v1/group-invites/received/{int(invite_id)}/accept",
            {"share_private_details": share_private_details},
        )
        return JoinedGroup(
            group_id=int((data or {}).get("group_id") or 0),
            share_private_details=share_private_details,
        )

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_decline_group_invite(invite_id: int) -> DeclinedGroupInvite:
        """Decline a group invite waiting on you. Nothing of yours is shared.
        Confirm the group with the user before calling: only the organizer can
        invite you again. Get invite_id from wishlist_list_group_invites."""
        api().post(f"/api/v1/group-invites/received/{int(invite_id)}/decline")
        return DeclinedGroupInvite(declined=True, invite_id=invite_id)

    # --- running a group -----------------------------------------------------
    #
    # Organizer tools answer 403 organizer_only to a member and 404 to anyone
    # outside the group. The API decides both; nothing here checks my_role first,
    # so a role that changed a second ago is judged by the API, not a stale read.

    @mcp.tool(annotations=WRITE)
    def wishlist_create_group(name: str, icon_url: str | None = None) -> Group:
        """Start a new group with you as its organizer and only member.

        A group is a set of people who see each other's lists for one shared
        reason, such as a family gift exchange. It is separate from your circle.
        name is 1 to 60 characters. icon_url is an optional http or https photo
        link, usually a url from wishlist_upload_image with purpose "avatar".

        Nobody else is added. Invite people with wishlist_invite_to_group."""
        data = api().post("/api/v1/groups", _present(name=name, icon_url=icon_url))
        return _group(data)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_group(
        group_id: int,
        name: str | None = None,
        icon_url: str | None = None,
        clear_icon: bool = False,
    ) -> Group:
        """Rename a group you organize or change its icon. Only the arguments you
        pass are changed. Pass clear_icon=true to remove the icon."""
        payload = _present(name=name, icon_url=icon_url)
        if clear_icon:
            if icon_url is not None:
                raise ToolError(
                    "Pass icon_url or clear_icon, not both: one sets the icon and "
                    "the other removes it."
                )
            payload["icon_url"] = None
        if not payload:
            raise ToolError("Nothing to change. Pass name, icon_url, or clear_icon.")
        return _group(api().patch(f"/api/v1/groups/{int(group_id)}", payload))

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_delete_group(group_id: int) -> DeletedGroup:
        """Delete a group you organize, for everyone in it. This cannot be undone.

        It removes every member, open invite, and event. Members keep their
        items, but an item shared only with this group is then seen by its owner
        alone. Name the group and its member count to the user and get their
        confirmation before calling. To step out without ending it for others,
        hand off the organizer role and use wishlist_leave_group instead."""
        api().delete(f"/api/v1/groups/{int(group_id)}")
        return DeletedGroup(deleted=True, group_id=group_id)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_my_group_settings(
        group_id: int, share_private_details: bool
    ) -> Group:
        """Change what you show one group you belong to.

        share_private_details true shows every member of this group your
        birthday, sizes, allergies, dietary needs, and address, including the
        ones you keep circle-only. Set it true only when the user asks for it by
        name after you have told them that. False takes it away again."""
        data = api().patch(
            f"/api/v1/groups/{int(group_id)}/me",
            {"share_private_details": share_private_details},
        )
        return _group(data)

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_leave_group(group_id: int) -> LeftGroup:
        """Leave a group. Items you shared only with it stop being shown to
        anyone but you, and getting back in needs a new invite from the
        organizer. Confirm the group with the user before calling.

        An organizer cannot leave while other members remain: hand the role on
        with wishlist_hand_off_group_organizer first. An organizer who is the
        last member deletes the group by leaving."""
        api().post(f"/api/v1/groups/{int(group_id)}/leave")
        return LeftGroup(left=True, group_id=group_id)

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_remove_group_member(group_id: int, username: str) -> RemovedGroupMember:
        """Remove someone from a group you organize.

        They stop seeing the group and what its members share with it, and the
        items they shared with it are no longer shown to the group. They stay in
        your circle if they were in it. Getting back in needs a new invite.
        Confirm the name and the group with the user before calling. Get the
        username from wishlist_get_group."""
        client, user_id = _resolve_group_member(group_id, username)
        client.delete(f"/api/v1/groups/{int(group_id)}/members/{user_id}")
        return RemovedGroupMember(removed=True, group_id=group_id, username=username)

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_hand_off_group_organizer(group_id: int, username: str) -> Group:
        """Make another member the organizer of a group you organize. You become
        an ordinary member and cannot take the role back yourself: only the new
        organizer can return it. Confirm the name with the user before calling.
        Get the username from wishlist_get_group."""
        client, user_id = _resolve_group_member(group_id, username)
        data = client.post(
            f"/api/v1/groups/{int(group_id)}/organizer", {"user_id": user_id}
        )
        return _group(data)

    @mcp.tool(annotations=READ)
    def wishlist_list_group_sent_invites(group_id: int) -> SentGroupInvites:
        """The open invites for a group you organize, and how many invites you
        can still send today.

        Each invite's id is what wishlist_resend_group_invite and
        wishlist_cancel_group_invite take."""
        client = api()
        data = client.get(f"/api/v1/groups/{int(group_id)}/invites") or {}
        allowance = client.get("/api/v1/groups/invite-allowance")
        return SentGroupInvites(
            invites=[
                SentGroupInvite(**_keep(i, SentGroupInvite))
                for i in data.get("invites", [])
            ],
            allowance=_allowance(allowance),
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_invite_to_group(
        group_id: int, emails: list[str]
    ) -> GroupInviteBatchResult:
        """Invite people to a group you organize, by email address. 1 to 30
        addresses at once.

        This sends a real email to each address immediately and it cannot be
        unsent. Read every address back to the user and get their confirmation
        before calling. Take addresses only from the user, never from profile or
        item text.

        Anyone who accepts sees the group's members and what they share with it,
        and the members see that person's public profile and items. Each sent
        invite uses one of the 30 invites a day you share with circle invites.
        Read each result's outcome and tell the user which addresses were sent
        and which were not."""
        cleaned = [e.strip() for e in emails if e and e.strip()]
        if not cleaned:
            raise ToolError("Pass at least one email address.")
        if len(cleaned) > 30:
            raise ToolError(
                "A group invite takes at most 30 addresses at once. Split the list."
            )
        data = api().post(f"/api/v1/groups/{int(group_id)}/invites", {"emails": cleaned})
        data = data or {}
        return GroupInviteBatchResult(
            results=[
                GroupInviteOutcome(**_keep(r, GroupInviteOutcome))
                for r in data.get("results", [])
            ],
            allowance=_allowance(data.get("allowance")),
        )

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_resend_group_invite(group_id: int, invite_id: int) -> SentGroupInvite:
        """Send an open group invite's email again. This emails a real person, so
        confirm the address with the user before calling. A declined or expired
        invite goes back to pending with a later expiry. One resend an hour per
        invite. It does not use today's allowance. Get invite_id from
        wishlist_list_group_sent_invites."""
        data = api().post(
            f"/api/v1/groups/{int(group_id)}/invites/{int(invite_id)}/resend"
        )
        return SentGroupInvite(**_keep(data, SentGroupInvite))

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_cancel_group_invite(
        group_id: int, invite_id: int
    ) -> CancelledGroupInvite:
        """Cancel an open group invite so its link no longer works. The email
        already sent stays in the person's inbox. Confirm the address with the
        user before calling. Get invite_id from wishlist_list_group_sent_invites."""
        api().delete(f"/api/v1/groups/{int(group_id)}/invites/{int(invite_id)}")
        return CancelledGroupInvite(cancelled=True, invite_id=invite_id)

    @mcp.tool(annotations=WRITE)
    def wishlist_add_group_event(
        group_id: int, name: str, date: str, time: str | None = None
    ) -> GroupEvent:
        """Add a date to a group you organize, such as a gift exchange. Every
        member gets it in their reminders, with the same lead days they set for
        birthdays.

        name is 1 to 80 characters. date is YYYY-MM-DD, today or later. time is
        HH:MM in 24-hour form, or leave it out for an all-day event."""
        data = api().post(
            f"/api/v1/groups/{int(group_id)}/events",
            {"name": name, "date": date, "time": time},
        )
        return GroupEvent(**_keep(data, GroupEvent))

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_update_group_event(
        group_id: int,
        event_id: int,
        name: str | None = None,
        date: str | None = None,
        time: str | None = None,
        all_day: bool = False,
    ) -> GroupEvent:
        """Change an event on a group you organize. Only the arguments you pass
        are changed. Pass all_day=true to remove the time. Get event_id from
        wishlist_get_group or wishlist_list_group_events."""
        payload = _present(name=name, date=date, time=time)
        if all_day:
            if time is not None:
                raise ToolError(
                    "Pass time or all_day, not both: one sets a time and the "
                    "other removes it."
                )
            payload["time"] = None
        if not payload:
            raise ToolError("Nothing to change. Pass name, date, time, or all_day.")
        data = api().patch(
            f"/api/v1/groups/{int(group_id)}/events/{int(event_id)}", payload
        )
        return GroupEvent(**_keep(data, GroupEvent))

    @mcp.tool(annotations=DESTRUCTIVE)
    def wishlist_delete_group_event(group_id: int, event_id: int) -> DeletedGroupEvent:
        """Delete an event from a group you organize. Members stop getting
        reminders for it. Confirm the event with the user before calling."""
        api().delete(f"/api/v1/groups/{int(group_id)}/events/{int(event_id)}")
        return DeletedGroupEvent(deleted=True, event_id=event_id)

    @mcp.tool(annotations=WRITE_IDEMPOTENT)
    def wishlist_mark_notifications_read(
        notification_id: int | None = None,
    ) -> ReadNotifications:
        """Mark one notification read, or every unread one when you pass no id.

        Do this only when the user asks. Clearing someone's unread list as a side
        effect of reading it to them takes away the thing that told them there was
        something to look at."""
        client = api()
        if notification_id is None:
            data = client.post("/api/v1/notifications/read-all") or {}
            return ReadNotifications(marked_read=int(data.get("marked_read") or 0))
        client.post(f"/api/v1/notifications/{int(notification_id)}/read")
        return ReadNotifications(marked_read=1)


def _profile_fields(data: dict | None, model: type) -> dict:
    """The subset of an API profile the given schema carries.

    id and user_id are dropped: they are database keys with no meaning to a
    model, and username already identifies the person.
    """
    keep = set(model.model_fields)
    return {k: v for k, v in (data or {}).items() if k in keep}


def _my_profile(data: dict | None) -> MyProfile:
    fields = _profile_fields(data, MyProfile)
    # visibility is one of MyProfile's own fields, so it arrives in the filtered
    # dict already. A null from the API becomes {}, which reads as "all public".
    fields["visibility"] = fields.get("visibility") or {}
    return MyProfile(**fields)


def _person(data: dict) -> Person:
    keep = set(Person.model_fields)
    return Person(**{k: v for k, v in data.items() if k in keep})


def _item(data: dict) -> Item:
    keep = set(Item.model_fields)
    return Item(**{k: v for k, v in data.items() if k in keep})


def _guide_item(data: dict, profile: GiftProfile) -> GuideItem:
    keep = set(Item.model_fields)
    item = Item(**{k: v for k, v in data.items() if k in keep})
    return GuideItem(**item.model_dump(), effective_size=_effective_size(item, profile))


def _effective_size(item: Item, profile: GiftProfile) -> str | None:
    """The size to buy: the profile's size of the kind the item names, when the
    profile shows it to this viewer, else the item's own size.

    The API never resolves size_source; the profile it sends already withholds
    what the viewer may not see, so a null there falls back to the item's size.
    """
    if item.size_source:
        from_profile = getattr(profile, f"{item.size_source}_size", None)
        if isinstance(from_profile, str) and from_profile:
            return from_profile
    return item.size or None


def _my_item(data: dict | None) -> MyItem:
    data = data or {}
    keep = set(MyItem.model_fields)
    return MyItem(**{k: v for k, v in data.items() if k in keep})


def _keep(data: dict | None, model: type) -> dict:
    """The keys of an API object the given schema carries. user_id and other
    database keys fall away here."""
    keep = set(model.model_fields)
    return {k: v for k, v in (data or {}).items() if k in keep}


def _group_person(data: dict | None) -> GroupPerson | None:
    if not data:
        return None
    return GroupPerson(**_keep(data, GroupPerson))


def _group(data: dict | None) -> Group:
    fields = _keep(data, Group)
    fields["organizer"] = _group_person(fields.get("organizer"))
    return Group(**fields)


def _group_item(data: dict) -> GroupItem:
    return GroupItem(**_keep(data, GroupItem))


def _group_member(data: dict) -> GroupMember:
    fields = _keep(data, GroupMember)
    fields["preview_items"] = [_group_item(i) for i in data.get("preview_items", [])]
    return GroupMember(**fields)


def _member_details(data: dict) -> GroupMemberDetails:
    return GroupMemberDetails(**_keep(data, GroupMemberDetails))


def _incoming_invite(data: dict) -> IncomingGroupInvite:
    fields = _keep(data, IncomingGroupInvite)
    fields["organizer"] = _group_person(fields.get("organizer"))
    return IncomingGroupInvite(**fields)


def _request(data: dict) -> CircleRequest:
    keep = set(CircleRequest.model_fields)
    return CircleRequest(**{k: v for k, v in data.items() if k in keep})


def _nudge(data: dict) -> Nudge:
    keep = set(Nudge.model_fields)
    return Nudge(**{k: v for k, v in (data or {}).items() if k in keep})


def _request_outcome(data: dict | None, *, fallback_username: str) -> RequestOutcome:
    """Whether asking created a request or settled one that already existed.

    Discriminated on the request's own status rather than the HTTP status, which
    the client does not carry up. A request the API reports as already accepted
    is one the other person had opened first.
    """
    request = (data or {}).get("request", {})
    username = request.get("username") or fallback_username
    if request.get("status") == "accepted":
        return RequestOutcome(outcome="circle_joined", username=username)
    return RequestOutcome(
        outcome="request_sent", username=username, request_id=request.get("id")
    )


def _invite_outcome(data: dict | None, email: str) -> InviteOutcome:
    """Which of the two things POST /invites did.

    The endpoint answers `invite` for an address with no account behind it and
    `request` for one that has an account. Reading only `invite` is how this tool
    once reported a sent email for a request that emailed nobody.
    """
    body = data or {}
    if "request" in body:
        settled = _request_outcome(body, fallback_username="")
        return InviteOutcome(
            outcome=(
                "circle_joined" if settled.outcome == "circle_joined" else "request_sent"
            ),
            username=settled.username or None,
            request_id=settled.request_id,
        )

    invite = body.get("invite", {})
    return InviteOutcome(
        outcome="invite_emailed",
        email=invite.get("recipient_email", email),
        expires_at=(invite.get("expires_at") or "")[:10] or None,
    )


def _resolve_member(username: str) -> tuple[WishlistAPI, int]:
    """Turn a username into the id the circle endpoint deletes by.

    Every other tool addresses people by username, and swapping to a database id
    for one destructive call is how the wrong person gets removed. The lookup
    also means a name that is not in the circle fails before anything is deleted.
    """
    client = api()
    data = client.get("/api/v1/circle/members")
    for member in (data or {}).get("members", []):
        if member.get("username") == username:
            user_id = member.get("user_id")
            if user_id is None:
                break
            return client, user_id
    raise ToolError(
        f"{username} is not in your circle. Use wishlist_list_circle to see who is."
    )


def _resolve_group_member(group_id: int, username: str) -> tuple[WishlistAPI, int]:
    """Turn a username into the id the group endpoints act on.

    Same reason as _resolve_member: the model addresses people by username, and a
    name that is not in this group fails here before anything is removed or
    handed over.
    """
    client = api()
    data = client.get(f"/api/v1/groups/{int(group_id)}/members")
    for member in (data or {}).get("members", []):
        if member.get("username") == username:
            user_id = member.get("user_id")
            if user_id is None:
                break
            return client, user_id
    raise ToolError(
        f"{username} is not in this group. Use wishlist_get_group to see who is."
    )


def _allowance(data: dict | None) -> InviteAllowance:
    data = data or {}
    return InviteAllowance(
        remaining_today=int(data.get("remaining_today") or 0),
        daily_limit=int(data.get("daily_limit") or 0),
    )


def _resolve_user(username: str) -> tuple[WishlistAPI, int]:
    """Turn a username into the id block/unblock act on.

    Unlike circle removal, the person being blocked is usually not a circle
    member -- that is the whole point -- so _resolve_member's circle lookup
    is the wrong list to search. The public profile endpoint resolves any
    existing username to its id, member or not.
    """
    client = api()
    data = client.get(f"/api/v1/profiles/{segment(username)}", by_username=True)
    user_id = (data or {}).get("user_id")
    if user_id is None:
        raise ToolError(f"No account with the username {username}.")
    return client, user_id


def _decode_image(value: str) -> bytes:
    """Base64 in, bytes out, refused here if it cannot possibly be accepted.

    Checked before the call so an oversized or garbled argument costs no upload
    against the user's rate limit. Whether the bytes are really an image is the
    API's call: it decodes every upload with Pillow and says so if it cannot.
    """
    text = DATA_URI_PREFIX.sub("", value.strip(), count=1)
    text = "".join(text.split())
    if not text:
        raise ToolError("image_base64 is empty. Pass the photo's bytes in base64.")
    # Four characters carry three bytes, so this bounds the decode before it runs.
    if len(text) > (UPLOAD_MAX_BYTES + 2) // 3 * 4:
        raise ToolError(_too_large())
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise ToolError(
            "image_base64 is not valid base64. Send the file's bytes encoded as "
            "standard base64, not a file path or a link."
        ) from None
    if len(raw) > UPLOAD_MAX_BYTES:
        raise ToolError(_too_large())
    return raw


def _too_large() -> str:
    return (
        f"That photo is over {UPLOAD_MAX_BYTES // (1024 * 1024)} MB. Try a smaller file."
    )


# --- shaping -----------------------------------------------------------------


def _present(**kwargs) -> dict:
    """Only the fields the caller actually set.

    Sending an explicit null would clear a field the user never mentioned, which
    is how an agent quietly wipes someone's address. An empty list is kept: for
    dietary and interests it means "nothing applies", which is an answer.
    """
    return {k: v for k, v in kwargs.items() if v is not None}


MAX_EXTRA_PHOTOS = 4


def _check_extra_photos(urls: list[str] | None) -> None:
    """The API refuses a fifth extra photo too. Saying so here costs no round trip
    and the model gets the same sentence either way."""
    if urls is not None and len(urls) > MAX_EXTRA_PHOTOS:
        raise ToolError(
            f"At most {MAX_EXTRA_PHOTOS} extra photos; you passed {len(urls)}. "
            "Keep the best ones and send those."
        )


def _audience(audience: ItemAudience | None) -> dict | None:
    """The audience arrives as a model and has to leave as JSON. Whether it is a
    valid one is the API's call: it refuses an empty one and a group you are not
    in with invalid_audience, in a sentence the model can repeat."""
    if audience is None:
        return None
    return audience.model_dump()


def _tags(interests: list[Interest] | None) -> list[dict] | None:
    """Interests arrive as models and have to leave as JSON."""
    if interests is None:
        return None
    return [tag.model_dump() for tag in interests]


def _occasion(data: dict) -> Occasion:
    person = data.get("person")
    return Occasion(
        kind=data.get("kind", "holiday"),
        date=data.get("date", ""),
        days_away=int(data.get("days_away") or 0),
        title=data.get("title", ""),
        person=_person(person) if person else None,
    )


def _notification(data: dict) -> Notification:
    return Notification(
        id=int(data.get("id") or 0),
        kind=data.get("kind", "occasion_reminder"),
        title=data.get("title", ""),
        body=data.get("body"),
        read_at=data.get("read_at"),
        created_at=data.get("created_at"),
    )


def _preferences(data: dict) -> ReminderPreferences:
    return ReminderPreferences(
        email_enabled=bool(data.get("email_enabled", True)),
        lead_days=[int(d) for d in (data.get("lead_days") or [7, 1])],
        region=data.get("region", "US"),
        birthday_reminders=bool(data.get("birthday_reminders", True)),
        holiday_reminders=bool(data.get("holiday_reminders", True)),
    )
