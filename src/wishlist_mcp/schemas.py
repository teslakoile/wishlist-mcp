"""Return shapes for the tool surface.

Each becomes a tool's outputSchema, so clients get structured content rather than
a JSON string. There is deliberately no {"data": ...} envelope: that is an HTTP
convention, and a tool return is not an HTTP response, so the extra nesting is one
level the model walks past on every call.

Field descriptions here are interface, not documentation. The calling model reads
them, and they are the only thing standing between it and a confident wrong answer.
"""

from typing import Literal

from pydantic import BaseModel, Field

Priority = Literal["low", "medium", "high"]
Visibility = Literal["public", "circle_only"]
ImagePurpose = Literal["avatar", "item"]
# Which profile size an item's size is: the owner's shirt_size, shoe_size,
# pants_size, or ring_size.
SizeSource = Literal["shirt", "shoe", "pants", "ring"]
InviteState = Literal["valid", "used", "expired"]

# Mirrors DietaryValue, GiftFormatValue, InterestCategory, and PriceComfortValue in
# the wishlist API's schemas/profile.py. Repeated rather than imported, because this
# server does not depend on the backend package. When the API adds a value, add it
# here too, or the tool refuses input the website accepts.
Dietary = Literal[
    "vegetarian",
    "vegan",
    "pescatarian",
    "halal",
    "kosher",
    "gluten_free",
    "dairy_free",
    "no_alcohol",
    "no_caffeine",
]
GiftFormat = Literal[
    "things",
    "experiences",
    "consumables",
    "donations",
    "no_preference",
]
Gender = Literal["female", "male", "non_binary", "other"]
PriceComfort = Literal[
    "under_25",
    "under_50",
    "under_100",
    "no_limit",
    "surprise_me",
]
InterestCategory = Literal[
    "hobby",
    "cuisine",
    "drink",
    "brand_i_love",
    "media",
    "collects",
    "gift_card",
    "pet",
]

# What the signed-in user is to another person. One enum rather than several
# booleans, because two booleans can contradict each other.
Relationship = Literal["self", "circle", "request_sent", "request_received", "none"]


class Interest(BaseModel):
    """One gift-inspiration tag."""

    category: InterestCategory
    value: str = Field(description="Short free text, at most 40 characters.")


class Birthday(BaseModel):
    """Month and day with no year, which is all anyone but the owner is shown."""

    month: int
    day: int


class Person(BaseModel):
    username: str
    display_name: str | None = Field(
        None, description="Null when the person hides their display name from you."
    )
    avatar_url: str | None = None
    relationship: Relationship = Field(
        "none",
        description="What you are to this person right now. 'circle' means you are "
        "already in each other's circles. 'request_sent' means you have asked and "
        "they have not answered, so asking again is refused. 'request_received' "
        "means they asked you, and wishlist_accept_circle_request settles it. "
        "'none' means you can ask with wishlist_request_circle.",
    )


class GiftProfile(BaseModel):
    """Profile fields you are allowed to see.

    A field withheld because the person marked it circle_only comes back null and
    its visibility key is listed in hidden_from_you. A field that is null and absent
    from hidden_from_you is simply not filled in. Do not tell the user someone has
    no shirt size when the truth is that it is private.
    """

    username: str
    hidden_from_you: list[str] = Field(
        default_factory=list,
        description="Visibility keys withheld from you, for example "
        "['address', 'allergies']. Empty when you can see everything. Note that "
        "'address' covers all six address fields plus delivery_notes at once, and "
        "'birth_date' covers birthday. Tell the user they can ask to join this "
        "person's circle to see these.",
    )
    display_name: str | None = None
    bio: str | None = None
    gender: Gender | None = Field(
        None,
        description="Which cut their shirt, pants, and shoe sizes refer to. "
        "Circle-only by default. It is not a pronoun: do not choose pronouns "
        "from it, and use their name when you write about them.",
    )
    avatar_url: str | None = None
    birthday: Birthday | None = Field(
        None,
        description="Month and day only. Nobody but the owner is ever shown the "
        "year, so do not state or infer this person's age.",
    )
    shirt_size: str | None = None
    shoe_size: str | None = None
    pants_size: str | None = None
    ring_size: str | None = None
    shirt_size_note: str | None = Field(
        None,
        description="Free text beside the shirt size, for what one size cannot "
        "say, such as 'L/XL'. Read it with the size: it can change which size to "
        "buy. Hidden whenever the size is.",
    )
    shoe_size_note: str | None = Field(
        None, description="Free text beside the shoe size. Read it with the size."
    )
    pants_size_note: str | None = Field(
        None, description="Free text beside the pants size. Read it with the size."
    )
    ring_size_note: str | None = Field(
        None, description="Free text beside the ring size. Read it with the size."
    )
    preferred_brands: str | None = None
    preferred_colors: str | None = None
    gift_format_preference: GiftFormat | None = Field(
        None,
        description="The kind of gift they want at all. 'experiences' means a "
        "concert ticket over an object; 'consumables' means something that gets "
        "used up; 'donations' means give to a cause instead.",
    )
    price_comfort: PriceComfort | None = Field(
        None,
        description="What they are comfortable receiving. 'surprise_me' means they "
        "would rather not set a number, not that any amount is welcome.",
    )
    interests: list[Interest] | None = Field(
        None,
        description="Gift-inspiration tags. Null means withheld or unanswered; an "
        "empty list means they answered and listed nothing.",
    )
    allergies: str | None = Field(
        None,
        description="Free text, and it answers harm. Read it before suggesting food, "
        "drink, cosmetics, or anything with animal fibre.",
    )
    dietary: list[Dietary] | None = Field(
        None,
        description="Rules they keep, which is a different question from allergies. "
        "Treat each as a hard constraint: 'no_alcohol' rules out wine however good. "
        "Null means withheld or unanswered; an empty list means nothing applies.",
    )
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    country: str | None = None
    delivery_notes: str | None = Field(
        None,
        description="How to deliver without spoiling the surprise. Rides the "
        "'address' visibility key.",
    )
    things_i_dont_want: str | None = Field(
        None, description="Taste. What to avoid buying."
    )
    already_own: str | None = Field(
        None, description="Inventory. What they have already, so you do not duplicate it."
    )
    profile_reviewed_at: str | None = Field(
        None,
        description="ISO-8601 UTC, when they last saved their profile. Sizes and "
        "interests go stale; if this is old, say so rather than trusting it.",
    )
    wishlist_reviewed_at: str | None = Field(
        None,
        description="ISO-8601 UTC, when they last edited their wishlist or "
        "confirmed it was current. The same staleness warning applies, and this "
        "is the one that matters when the task is buying from the list.",
    )
    nudges_enabled: bool = Field(
        True,
        description="Whether this person accepts nudges. False means "
        "wishlist_send_nudge will refuse; say so rather than trying.",
    )


class MyProfile(GiftProfile):
    birth_date: str | None = Field(
        None,
        description="ISO-8601 date including the year. Only ever your own; other "
        "people's profiles carry birthday, which has no year.",
    )
    visibility: dict[str, Visibility] = Field(
        default_factory=dict,
        description="Visibility per key, not per field. The eighteen keys are "
        "display_name, bio, gender, birth_date, shirt_size, shoe_size, pants_size, "
        "ring_size, preferred_brands, preferred_colors, gift_format_preference, "
        "price_comfort, interests, allergies, dietary, address, "
        "things_i_dont_want, and already_own. 'address' covers all six address "
        "fields plus delivery_notes at once, 'birth_date' covers birthday, and "
        "each size key covers its note too. "
        "username, avatar_url, profile_reviewed_at, wishlist_reviewed_at, "
        "and nudges_enabled have no key: they are always public.",
    )


class Item(BaseModel):
    id: int
    name: str
    url: str | None = None
    store_notes: str | None = None
    priority: Priority | None = None
    size: str | None = None
    size_source: SizeSource | None = Field(
        None,
        description="Set when this item's size is the owner's own profile size of "
        "that kind: 'shirt' means their shirt_size, 'shoe' their shoe_size, "
        "'pants' their pants_size, 'ring' their ring_size. The profile holds the "
        "number, so read it there; the gift guide resolves it for you in "
        "effective_size. size is the owner's own note and the fallback when the "
        "profile has nothing.",
    )
    color: str | None = Field(None, description="The colour of this variant at the shop.")
    brand: str | None = Field(None, description="The brand of this item.")
    category: str | None = None
    image_url: str | None = None
    extra_image_urls: list[str] = Field(
        default_factory=list,
        description="More photo links after the cover image_url, in the order the "
        "owner put them. Empty when the item has only a cover. At most 4.",
    )
    price_min: float | None = Field(
        None,
        description="The lowest price, in price_currency. Equal to price_max for a "
        "single price. Null with price_max set means 'up to price_max'.",
    )
    price_max: float | None = Field(
        None,
        description="The highest price, in price_currency. Null with price_min set "
        "means 'from price_min'. Both null means no price was given.",
    )
    price_currency: str | None = Field(
        None,
        description="ISO 4217 code of the shop the price came from, for example "
        "PHP or USD. Never convert it: state the price in this currency, as "
        "'₱2,695' for a single price, '₱2,000 – ₱3,000' for a range, 'Up to "
        "₱3,000' or 'From ₱2,000'. If it differs from the user's own currency, "
        "say so rather than guessing an exchange rate.",
    )


class ItemAudience(BaseModel):
    """Who sees one of your own items. Sent to wishlist_add_item and
    wishlist_update_item, and read back on every item of your own."""

    everyone: bool = Field(
        False,
        description="True makes the item public. circle and group_ids are then "
        "ignored and come back as false and [].",
    )
    circle: bool = Field(
        False,
        description="True shows the item to everyone in your circle.",
    )
    group_ids: list[int] = Field(
        default_factory=list,
        description="Groups that see the item, by id from wishlist_list_groups. "
        "Only groups you belong to. A member of one of these groups sees the item "
        "inside that group only, and a circle member who is not in it does not "
        "see it at all unless circle is also true.",
    )


class MyItem(Item):
    visibility: Visibility = Field(
        description="'public' when audience.everyone is true, else 'circle_only'. "
        "circle_only alone does not say who sees the item: read audience for that."
    )
    audience: ItemAudience | None = Field(
        None,
        description="Who sees this item. Everyone false, circle false, and "
        "group_ids empty means only you, which happens after you leave the last "
        "group the item was shared with.",
    )


class GuideItem(Item):
    """An item as the gift guide returns it: the raw fields plus the size that
    applies."""

    effective_size: str | None = Field(
        None,
        description="The size to buy. When size_source is set and the profile "
        "shows that size to you, it is the profile's value; otherwise it is the "
        "item's own size. Null means no size is known, or the profile hides it "
        "from you (check hidden_from_you).",
    )


class GiftGuide(BaseModel):
    profile: GiftProfile
    items: list[GuideItem]
    in_your_circle: bool = Field(
        description="False means you are seeing only their public information, and "
        "there may be more they share with their circle. An empty hidden_from_you "
        "does not tell you this on its own: it also happens when the person hides "
        "nothing from anyone."
    )


SharedAs = Literal["group", "public"]
GroupRole = Literal["organizer", "member"]


class GroupItem(Item):
    """A wishlist item as a group shows it."""

    shared_as: SharedAs = Field(
        description="'group' means the owner shares this item with this group and "
        "it is not public: keep it inside the group, and do not mention it to "
        "anyone outside it. 'public' means anyone can see it."
    )


class GroupPerson(BaseModel):
    username: str
    display_name: str | None = Field(
        None,
        description="Null when the person hides their display name from you.",
    )
    avatar_url: str | None = None


class GroupEvent(BaseModel):
    """A date a group's organizer set, such as a gift exchange."""

    id: int
    group_id: int
    name: str
    date: str = Field(description="ISO-8601 date, today or later.")
    time: str | None = Field(None, description="HH:MM, or null for all day.")


class MyGroupEvent(GroupEvent):
    group_name: str


class Group(BaseModel):
    """A group you belong to. Separate from your circle: joining a group adds
    nobody to anyone's circle."""

    id: int = Field(
        description="Pass this to wishlist_get_group, or in an item's "
        "audience.group_ids to share that item with this group."
    )
    name: str
    icon_url: str | None = None
    organizer: GroupPerson | None = None
    member_count: int = Field(
        description="Everyone in the group, you included. It can be higher than "
        "the members you are shown."
    )
    my_role: GroupRole
    share_private_details: bool = Field(
        description="Whether you show this group your circle-only profile fields: "
        "birthday, sizes, allergies, dietary needs, and address."
    )
    events: list[GroupEvent] = Field(
        default_factory=list, description="Today or later, soonest first."
    )
    created_at: str = Field(description="ISO-8601 UTC.")


class GroupMember(GroupPerson):
    role: GroupRole
    joined_at: str = Field(description="ISO-8601 UTC.")
    group_item_count: int = Field(
        description="Items this person shares with this group and nobody public."
    )
    public_item_count: int
    shares_private_details: bool = Field(
        description="Whether this person shows the group their circle-only "
        "profile fields."
    )
    preview_items: list[GroupItem] = Field(
        default_factory=list,
        description="At most 3, group items first. Call "
        "wishlist_get_group_member_wishlist for the whole list.",
    )


class GroupWithMembers(Group):
    members: list[GroupMember] = Field(
        description="Organizer first, then by when they joined. You are in it. "
        "Someone who has blocked you is left out."
    )


class GroupMemberDetails(BaseModel):
    """The profile fields a group shows. Each one is null when the member keeps
    it from this group, or has not filled it in."""

    birthday: Birthday | None = Field(
        None, description="Month and day only. Do not state or infer an age."
    )
    shirt_size: str | None = None
    shoe_size: str | None = None
    pants_size: str | None = None
    ring_size: str | None = None
    shirt_size_note: str | None = Field(
        None,
        description="Free text beside the shirt size, for what one size cannot "
        "say, such as 'L/XL'. Read it with the size: it can change which size to "
        "buy. Hidden whenever the size is.",
    )
    shoe_size_note: str | None = Field(
        None, description="Free text beside the shoe size. Read it with the size."
    )
    pants_size_note: str | None = Field(
        None, description="Free text beside the pants size. Read it with the size."
    )
    ring_size_note: str | None = Field(
        None, description="Free text beside the ring size. Read it with the size."
    )
    allergies: str | None = Field(
        None,
        description="Free text, and it answers harm. Read it before suggesting "
        "anything consumable.",
    )
    dietary: list[Dietary] | None = None
    address: str | None = Field(
        None, description="One line, joined from the address fields."
    )


class GroupMemberWishlist(BaseModel):
    member: GroupMember
    details: GroupMemberDetails | None = Field(
        None,
        description="Only what this member shares with this group: fields they "
        "made public, plus their circle-only fields when shares_private_details is "
        "true or you are in their circle. Null when nothing is shown. A null field "
        "is not evidence they have none.",
    )
    items: list[GroupItem] = Field(
        description="Group items first, then public ones, each in the owner's order."
    )


class IncomingGroupInvite(BaseModel):
    """An invite to a group, waiting on you."""

    id: int = Field(description="Pass this to accept or decline.")
    group_id: int
    group_name: str
    group_icon_url: str | None = None
    organizer: GroupPerson | None = None
    member_count: int
    sent_at: str = Field(description="ISO-8601 UTC.")


class JoinedGroup(BaseModel):
    group_id: int = Field(description="Pass this to wishlist_get_group.")
    share_private_details: bool


class DeclinedGroupInvite(BaseModel):
    declined: bool
    invite_id: int


GroupInviteStatus = Literal["pending", "declined", "expired"]
GroupInviteResult = Literal[
    "sent",
    "already_member",
    "already_invited",
    "invalid_email",
    "over_daily_limit",
    "email_failed",
]


class InviteAllowance(BaseModel):
    remaining_today: int = Field(
        description="Invites you can still send today. Circle invites, circle "
        "requests, and group invites share this one count, which resets at "
        "midnight UTC."
    )
    daily_limit: int


class SentGroupInvite(BaseModel):
    """An invite you sent as organizer that is still open."""

    id: int = Field(description="Pass this to resend or cancel the invite.")
    email: str
    status: GroupInviteStatus
    has_account: bool = Field(
        description="Whether the address belongs to a wishlist account."
    )
    email_failed: bool = Field(
        description="True when the last email did not send, so the person never "
        "got it. Resend it."
    )
    sent_at: str = Field(description="ISO-8601 UTC.")
    expires_at: str = Field(description="ISO-8601 UTC.")


class SentGroupInvites(BaseModel):
    invites: list[SentGroupInvite] = Field(
        description="Pending, declined, and expired invites. Accepted and "
        "cancelled ones are not listed."
    )
    allowance: InviteAllowance


class GroupInviteOutcome(BaseModel):
    email: str
    outcome: GroupInviteResult = Field(
        description="'sent' and 'email_failed' made an invite and used one of "
        "today's allowance. 'email_failed' means the email did not go out: resend "
        "it later. Every other outcome sent nothing."
    )


class GroupInviteBatchResult(BaseModel):
    results: list[GroupInviteOutcome] = Field(
        description="One per address, in the order you sent them, duplicates collapsed."
    )
    allowance: InviteAllowance


class DeletedGroup(BaseModel):
    deleted: bool
    group_id: int


class LeftGroup(BaseModel):
    left: bool
    group_id: int


class RemovedGroupMember(BaseModel):
    removed: bool
    group_id: int
    username: str


class CancelledGroupInvite(BaseModel):
    cancelled: bool
    invite_id: int


class DeletedGroupEvent(BaseModel):
    deleted: bool
    event_id: int


class CircleMember(BaseModel):
    """Someone in your circle.

    There is no join date. The wishlist API does not record one on this endpoint,
    and an empty string dressed up as a date is worse than its absence.
    """

    username: str
    display_name: str | None = None


class RemovedMember(BaseModel):
    removed: bool
    username: str


class BlockedPerson(BaseModel):
    """Someone you have blocked. No avatar, for the same reason CircleMember
    has none: nothing here needs a picture to act on."""

    username: str
    display_name: str | None = None


class BlockResult(BaseModel):
    blocked: bool
    username: str


class CircleRequest(BaseModel):
    """One pending request to join a circle."""

    id: int = Field(description="Pass this to accept or decline.")
    direction: Literal["incoming", "outgoing"] = Field(
        description="'incoming' means they asked you and it is yours to answer. "
        "'outgoing' means you asked and are waiting."
    )
    status: Literal["pending", "accepted", "declined"]
    username: str = Field(description="Always the other person, never you.")
    display_name: str | None = None
    created_at: str = Field(description="ISO-8601 UTC.")


class PendingRequests(BaseModel):
    incoming: list[CircleRequest] = Field(
        description="Requests waiting on you. Each one is a person asking to see "
        "what you share with your circle."
    )
    outgoing: list[CircleRequest] = Field(
        description="Requests you have sent that nobody has answered yet."
    )


class RequestOutcome(BaseModel):
    """What asking someone into your circle actually did."""

    outcome: Literal["request_sent", "circle_joined"] = Field(
        description="'request_sent' means they now have something to approve and "
        "nothing is shared yet. 'circle_joined' means they had already asked you, "
        "so asking back answered them: you are in each other's circles now and "
        "your circle_only fields are visible to them."
    )
    username: str
    request_id: int | None = Field(
        None,
        description="Set for request_sent, so you can find it again in "
        "wishlist_list_circle_requests.",
    )


class SettledRequest(BaseModel):
    outcome: Literal["accepted", "declined"]
    username: str = Field(description="The person who asked you.")


NudgePrompt = Literal[
    "list_current",
    "item_still_wanted",
    "sizes_current",
    "add_ideas",
    "item_other_color",
    "item_other_size",
    "item_more_detail",
]

# Mirrors NudgeAnswer in the wishlist API's schemas/nudge.py. Repeated rather than
# imported for the same reason the four profile enums are. Which answers belong to
# which question is not encoded here: read it off NudgePromptSpec.answers, because
# a wrong pairing is refused with invalid_answer.
NudgeAnswer = Literal[
    "still_current",
    "needs_updating",
    "still_want_it",
    "already_have_it",
    "changed_my_mind",
    "on_it",
    "not_right_now",
    "that_works",
    "only_as_listed",
    "any_color_is_fine",
    "will_add_details",
    "anything_like_it",
]


class NudgeAnswerOption(BaseModel):
    answer: NudgeAnswer
    label: str = Field(description="How the website words this answer.")


class NudgePromptSpec(BaseModel):
    """One question a nudge can ask, and the answers it accepts."""

    prompt: NudgePrompt
    question: str = Field(description="The question as the recipient reads it.")
    summary: str = Field(description="The same question described to the sender.")
    requires_item: bool = Field(
        description="True means wishlist_send_nudge needs an item_id from that "
        "person's wishlist. False means passing one is refused."
    )
    choice_label: str | None = Field(
        None,
        description="'Color' or 'Size' on the questions that take a choice, null "
        "on the rest.",
    )
    choices: list[str] | None = Field(
        None,
        description="The only values wishlist_send_nudge accepts as choice for "
        "this question. Null means it takes no choice. For a size question, "
        "prefer a value from the same size system as the item's own size.",
    )
    choice_question: str | None = Field(
        None,
        description="The question once a choice is made, with {choice} standing for it.",
    )
    answers: list[NudgeAnswerOption] = Field(
        description="The only answers wishlist_answer_nudge accepts for this "
        "question. Anything else is refused."
    )


class NudgeItem(BaseModel):
    """The wishlist item a nudge is about."""

    id: int | None = Field(
        description="Null means the owner has deleted the item since being asked, "
        "which answers the question on its own."
    )
    name: str
    url: str | None = None
    image_url: str | None = None


class Nudge(BaseModel):
    """One short question between two people in the same circle."""

    id: int = Field(description="Pass this to answer or dismiss.")
    direction: Literal["incoming", "outgoing"] = Field(
        description="'incoming' means they asked you and it is yours to answer. "
        "'outgoing' means you asked and are waiting."
    )
    status: Literal["pending", "answered", "dismissed"]
    prompt: NudgePrompt
    question: str = Field(
        description="The question in words. Quote this, do not "
        "invent a phrasing for the prompt key."
    )
    choice: str | None = Field(
        None,
        description="The color or size the sender asked about. Already worked "
        "into question.",
    )
    signed: bool = Field(
        False,
        description="Whether the sender put their name to it. Nudges are "
        "anonymous by default, and on an incoming one this is why username is "
        "null.",
    )
    answer: NudgeAnswer | None = None
    answer_label: str | None = Field(
        None, description="The answer in words, when there is one."
    )
    username: str | None = Field(
        None,
        description="The other person, never you. Null on an incoming nudge "
        "nobody signed: the server withholds it, so there is no way to find out "
        "who asked and no point looking. Say 'someone in your circle' and do not "
        "guess from the circle list. Always present on a nudge you sent.",
    )
    display_name: str | None = None
    item: NudgeItem | None = Field(
        None,
        description="Null for the questions that are about the whole list rather "
        "than one item, and for an item you are no longer allowed to see.",
    )
    created_at: str = Field(description="ISO-8601 UTC.")
    answered_at: str | None = None


class Nudges(BaseModel):
    incoming: list[Nudge] = Field(
        description="Questions waiting on you. Pending only: this is a to-do list."
    )
    outgoing: list[Nudge] = Field(
        description="Questions you asked. Still-waiting ones and those answered in "
        "the last thirty days. A nudge the other person dismissed is in neither "
        "list, and you are not told which happened."
    )


class InvitePreview(BaseModel):
    inviter_username: str
    inviter_display_name: str | None = None
    state: InviteState = Field(
        description="valid means it can still be accepted. used means someone has "
        "already accepted it. expired means the window closed."
    )


class UploadedImage(BaseModel):
    """A stored photo. Nothing shows it until its url is saved somewhere."""

    url: str = Field(
        description="Pass this as image_url (the cover) or in extra_image_urls "
        "(more photos) to wishlist_add_item or wishlist_update_item, or as "
        "avatar_url to wishlist_update_my_profile. "
        "Uploading alone changes nothing anyone can see."
    )
    width: int
    height: int
    bytes: int = Field(description="Size after the API re-encoded it as WebP.")


class DeletedItem(BaseModel):
    deleted: bool
    item_id: int


class InviteOutcome(BaseModel):
    """What inviting an address actually did.

    The wishlist API decides between two paths based on whether that address
    already has an account, and they are not interchangeable: only one of them
    sends an email. Report the outcome you got, not the one you asked for.
    """

    outcome: Literal["invite_emailed", "request_sent", "circle_joined"] = Field(
        description="'invite_emailed' means nobody held that address, so a signup "
        "link is on its way to it. 'request_sent' means they already have a "
        "wishlist account, so they got a request to approve in the app and no "
        "email link was sent. 'circle_joined' means they had already asked you, so "
        "this settled it and you are in each other's circles now."
    )
    email: str | None = Field(
        None, description="The address emailed. Set only for invite_emailed."
    )
    username: str | None = Field(
        None,
        description="Who the address turned out to be. Set for request_sent and "
        "circle_joined.",
    )
    expires_at: str | None = Field(
        None, description="ISO-8601 UTC date. Set only for invite_emailed."
    )
    request_id: int | None = Field(
        None,
        description="Set for request_sent, so you can find it again in "
        "wishlist_list_circle_requests.",
    )


class AcceptedInvite(BaseModel):
    accepted: bool
    inviter_username: str


# Mirrors REGIONS in the wishlist API's services/occasions.py. Repeated rather
# than imported, for the same reason the profile enums are: this server does not
# depend on the backend package. When the API adds a region, add it here too.
Region = Literal[
    "US",
    "CA",
    "GB",
    "IE",
    "AU",
    "NZ",
    "PH",
    "IN",
    "SG",
    "DE",
    "FR",
    "ES",
    "IT",
    "MX",
    "BR",
    "JP",
    "ZA",
]

OccasionKind = Literal["birthday", "holiday"]


class Occasion(BaseModel):
    """One date coming up, and who it belongs to."""

    kind: OccasionKind = Field(
        description="'birthday' belongs to a person in your circle and carries "
        "them in person. 'holiday' is a date this user's region marks and has no "
        "person attached."
    )
    date: str = Field(
        description="ISO-8601 date of the next occurrence, never the year of "
        "birth. A birthday returns the coming anniversary, so the year is always "
        "this year or next."
    )
    days_away: int = Field(description="Whole days from today. 0 means today.")
    title: str
    person: Person | None = Field(
        None,
        description="The person whose birthday this is. Null for a holiday. Pass "
        "their username to wishlist_get_gift_guide for what to actually buy.",
    )


class UpcomingOccasions(BaseModel):
    """What is coming up for the signed-in user.

    Birthdays appear only for people whose circle this user is in, and only when
    that person filled theirs in. An absent birthday is not evidence that someone
    has none: it may simply be unset, or they may not be in this user's circle.
    """

    from_date: str
    to_date: str
    occasions: list[Occasion] = Field(description="Soonest first.")


class ReminderPreferences(BaseModel):
    """How this user wants occasion reminders, and whether they are one."""

    email_enabled: bool = Field(
        description="False stops the email only. Reminders still reach the "
        "in-app feed and the calendar."
    )
    lead_days: list[int] = Field(
        description="How many days before an occasion a reminder is sent, "
        "longest notice first. One to four values, each 0 to 60."
    )
    region: Region = Field(
        description="Decides which holidays apply and what date they fall on. "
        "Mother's Day is the second Sunday of May in the US and three weeks "
        "before Easter in the UK."
    )
    birthday_reminders: bool
    holiday_reminders: bool


class Notification(BaseModel):
    """One entry in the in-app feed."""

    id: int = Field(description="Pass this to wishlist_mark_notification_read.")
    kind: Literal[
        "occasion_reminder",
        "invite_accepted",
        "circle_request_received",
        "circle_request_accepted",
    ]
    title: str
    body: str | None = None
    read_at: str | None = Field(
        None, description="ISO-8601 UTC, or null when it is still unread."
    )
    created_at: str | None = Field(None, description="ISO-8601 UTC.")


class NotificationFeed(BaseModel):
    unread_count: int
    notifications: list[Notification] = Field(description="Newest first.")


class ReadNotifications(BaseModel):
    """What marking notifications read actually changed."""

    marked_read: int = Field(
        description="How many rows moved from unread to read. 0 means they were "
        "already read, which is success, not a failure."
    )
