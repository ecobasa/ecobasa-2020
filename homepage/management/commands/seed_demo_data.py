"""
Seeds the local dev database with a small, tongue-in-cheek but structurally complete
demo dataset: users (the languages they speak, some with age and gender), communities
(every type/status, one with a public place), listings (offers & wishes, some with
photos, categorized as the listing form does), seeds & plants (every plant form, from
temperate to tropical climates, with hardiness zones), vehicles and tools to lend and
borrow (with loans, by the day and by the hour, also a community's), vehicles that come
with their owner (every way of driving) and one given away, a public good, things
salvaged from houses taken down and common goods in places of their own around the map
(every kind), skills (every level), skill wishes (user + community), skills and
knowledge shared from afar (with an online skill-sharing), matches (every status, every
target type), match messages, volunteer details, notifications (every tag), and
references (every impression and subject type, with confirmed/pending/declined skill
tags and gift names).

Safe to re-run — everything is get_or_create'd on a natural-ish key, so
running it twice won't duplicate data.

Listing/CommunityPhoto images come from seed_images/ (public domain / CC —
see seed_images/SOURCES.md for attribution), resized for repo size.

    docker compose exec django python manage.py seed_demo_data
"""
import os
from datetime import datetime, time as datetime_time, timedelta

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.geos import Point
from django.core.files import File
from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone

from communities import onboarding
from communities.models import Community, CommunityPhoto, Family, Membership, MembershipApplication, OnboardingQuestion
from gift_economy.gifts.models import Listing, ListingCategory
from gift_economy.gifts.things import WHITELISTED_KINDS
from gift_economy.matches.models import Contribution, Loan, Match, MatchMessage, StayDetails, loan_span
from notifications.models import Notification, SKILL_NUDGE_TEXT
from gift_economy.references.models import Reference, ReferenceSkill
from gift_economy.references.notifications import notify_reference_created
from gift_economy.gifts.skills.models import Skill, get_or_create_skill
from users.models import User

DEMO_PASSWORD = "ecobasa123"

# The country of a demo person or community, by its place (as the location picker sets
# it; tours and the gifts' country filter go by it)
COUNTRY_OF_PLACE = {
    "Görlitz, Germany": "DE", "Bautzen, Germany": "DE", "Ariège, France": "FR", "Utrecht, Netherlands": "NL",
    "Extremadura, Spain": "ES", "Alentejo, Portugal": "PT", "Puerto Viejo de Talamanca, Costa Rica": "CR",
    "Bocas del Toro, Panama": "PA", "Copenhagen, Denmark": "DK", "Montpellier, France": "FR",
}
SEED_IMAGES_DIR = os.path.join(os.path.dirname(__file__), "seed_images")


def _seed_image(field, filename):
    """Attach a local seed_images/ file to an unsaved ImageField, if not already set."""
    if field:
        return
    path = os.path.join(SEED_IMAGES_DIR, filename)
    with open(path, "rb") as fh:
        field.save(filename, File(fh), save=False)


def _day_start(day):
    return timezone.make_aware(datetime.combine(day, datetime_time.min))


def _as_the_form_would(listing, kind=None, category=None):
    """Its kind (also on older demo data), its categories as the listing form
    sets them (from what it is once recognized, always for seeds and vehicles, else the
    one given; none for skills), and no own place where it is just where its person is."""
    changed = []
    if kind and listing.kind != kind:
        listing.kind = kind
        changed.append("kind")
    owner = listing.owner
    if (listing.location and not listing.community_id and owner.location
            and listing.location.equals_exact(owner.location, 1e-6)):
        listing.location, listing.location_name = None, ""
        changed += ["location", "location_name"]
    if changed:
        # Saving all of it recognizes what it is again
        listing.save()
    if listing.kind in Listing.CATEGORY_KINDS and (listing.thing_id or listing.kind in WHITELISTED_KINDS):
        listing.categories.set(Listing.thing_categories(listing.thing, listing.kind))
    elif listing.kind not in Listing.THING_KINDS:
        listing.categories.clear()
    elif category:
        listing.categories.set(ListingCategory.objects.filter(slug=category))


class Command(BaseCommand):
    help = "Seed the local dev database with themed demo data (safe to re-run)"

    def handle(self, *args, **options):
        users = self._seed_users()
        communities = self._seed_communities(users)
        self._seed_members(users, communities)
        self._seed_how_we_live(communities)
        self._seed_onboarding(communities)
        self._seed_listings(users)
        self._seed_seeds_and_plants(users, communities)
        self._seed_community_photos(communities)
        skills = self._seed_skills()
        self._seed_user_skills(users, skills)
        self._seed_community_skills(communities, skills)
        self._seed_skill_wishes(users, communities, skills)
        self._seed_matches_and_notifications(users, communities)
        self._seed_lending(users, communities)
        self._seed_references(users, communities)
        self._seed_projects(users, communities)
        self._seed_community_events(users, communities)
        self._seed_gift_circles(users, communities)
        self._seed_skill_sharing(users)
        self._seed_goods_around(users, communities)
        self._seed_tours(users, communities)
        self._seed_gift_circles_on_tours(users, communities)

        self.stdout.write(self.style.SUCCESS(
            "\nDone. Log in as any of these (password: %s):" % DEMO_PASSWORD
        ))
        for u in users.values():
            self.stdout.write(f"  {u.email}")

    # ── Users ────────────────────────────────────────────────────────────

    def _seed_users(self):
        self.stdout.write("Seeding users…")
        specs = [
            dict(
                email="luna@ecobasa.demo", name="Luna Feldmann",
                about="Professional composter, amateur philosopher. Has strong opinions about worms.",
                world="Turns kitchen scraps into arguments about soil pH.",
                ecobasa_what="Finding a home for 17kg of zucchini before it finds one for me.",
                location_name="Görlitz, Germany", point=(14.9857, 51.1642),
                languages=["de", "en"],
                gender="female", birth_date="1988-04-12",
            ),
            dict(
                email="bjorn@ecobasa.demo", name="Björn Achterberg",
                about="Recovering banker turned goat whisperer. The goats are winning.",
                world="Redistributes firewood with more enthusiasm than technique.",
                ecobasa_what="Trading spreadsheets for compost heaps, one day at a time.",
                location_name="Bautzen, Germany", point=(14.4290, 51.1810),
                languages=["de", "en", "nl"],
            ),
            dict(
                email="ida@ecobasa.demo", name="Ida Wróbel",
                about="Mends bikes and jackets on the Polish side of the river. Not a member anywhere yet.",
                world="Carries spare inner tubes for strangers.",
                ecobasa_what="Meeting the people across the bridge.",
                location_name="Zgorzelec, Poland", point=(15.0083, 51.1496),
                languages=["pl", "en"],
            ),
            dict(
                email="mireille@ecobasa.demo", name="Mireille Dubois",
                about="Fermenting things since before it was cool. Ask me about my kombucha SCOBY hotel.",
                world="Believes most conflicts can be resolved with a jar of sauerkraut.",
                ecobasa_what="Finding someone whose sourdough starter has better boundaries than my ex.",
                location_name="Ariège, France", point=(1.6069, 42.9622),
                languages=["fr", "en", "es"],
                gender="female", birth_date="1971-06-30",
            ),
            dict(
                email="diego@ecobasa.demo", name="Diego Fernández",
                about="Shepherd, dreamer, terrible singer (ask the goats — they have complaints).",
                world="Builds things out of mud and stubbornness.",
                ecobasa_what="A wheelbarrow whose wheels still believe in themselves.",
                location_name="Extremadura, Spain", point=(-6.3372, 39.4750),
                languages=["es", "pt"],
                gender="male", birth_date="1979-09-03",
            ),
            dict(
                email="ana@ecobasa.demo", name="Ana Costa",
                about="Still finalizing the WhatsApp group name. Send land tips.",
                world="Manifesting an ecovillage via group chat and vibes.",
                ecobasa_what="A single, solitary plan for anything at all.",
                location_name="Alentejo, Portugal", point=(-7.9147, 38.5667),
                languages=["pt", "es", "en"],
            ),
            dict(
                email="sam@ecobasa.demo", name="Sam de Groot",
                about="Turns bureaucratic forms into modern art. Mostly out of spite.",
                world="Fights the printer so nobody else has to.",
                ecobasa_what="A printer that isn't possessed by a bureaucratic demon.",
                location_name="Utrecht, Netherlands", point=(5.1214, 52.0907),
                languages=["nl", "en", "de"],
                gender="non_binary", birth_date="1995-01-20",
            ),
            dict(
                email="valeria@ecobasa.demo", name="Valeria Mora",
                about="Grows cacao, raises seedlings, loses daily arguments with the howler monkeys.",
                world="Keeps a seed bank in a fridge that also, regrettably, holds the cheese.",
                ecobasa_what="Sending moringa north to people who think a frost is a personality trait.",
                location_name="Puerto Viejo de Talamanca, Costa Rica", point=(-82.7539, 9.6560),
                languages=["es", "en"],
            ),
            dict(
                email="nils@ecobasa.demo", name="Nils Haugen",
                about="Sailed around half the world, then forgot which half. Restores old boats in a Caribbean boatyard.",
                world="Lends his ketch to anyone who promises to talk to her nicely.",
                ecobasa_what="Someone to sail 'Albatroz' back to Europe before her barnacles unionise.",
                location_name="Bocas del Toro, Panama", point=(-82.2479, 9.3403),
                languages=["nb", "en", "es"],
            ),
            dict(
                email="freja@ecobasa.demo", name="Freja Holm",
                about="Spins yarn on the ferry, knits on the bus, unravels on Sundays.",
                world="Runs a repair café where nothing leaves without a darned elbow.",
                ecobasa_what="Wool that hasn't seen a factory, for jumpers that outlive me.",
                location_name="Copenhagen, Denmark", point=(12.5683, 55.6761),
                languages=["da", "en", "sv"],
            ),
            dict(
                email="jules@ecobasa.demo", name="Jules Arnaud",
                about="Teaches maths, brews tea, loses to the cat at chess.",
                world="Leaves jars of something fermented on the neighbours' doorsteps.",
                ecobasa_what="A kombucha culture that survives a teacher's holidays.",
                location_name="Montpellier, France", point=(3.8767, 43.6108),
                languages=["fr", "en"],
            ),
        ]

        users = {}
        for spec in specs:
            user, created = User.objects.get_or_create(
                email=spec["email"],
                defaults={
                    "name": spec["name"],
                    "about": spec["about"],
                    "world": spec["world"],
                    "ecobasa_what": spec["ecobasa_what"],
                    "location_name": spec["location_name"],
                    "location": Point(*spec["point"], srid=4326),
                    # Voluntary: some say, some don't
                    "gender": spec.get("gender", ""),
                    "birth_date": spec.get("birth_date"),
                    "languages": spec["languages"],
                },
            )
            if created:
                user.set_password(DEMO_PASSWORD)
                user.save()
            # Also on older demo data
            country = COUNTRY_OF_PLACE.get(spec["location_name"])
            if country and not user.country:
                user.country = country
                user.save(update_fields=["country"])
            if not user.languages:
                user.languages = spec["languages"]
                user.save(update_fields=["languages"])
            if spec.get("gender") and not user.gender:
                user.gender, user.birth_date = spec["gender"], spec["birth_date"]
                user.save(update_fields=["gender", "birth_date"])
            users[spec["email"]] = user
        return users

    # ── Communities ──────────────────────────────────────────────────────

    def _seed_communities(self, users):
        self.stdout.write("Seeding communities…")
        specs = [
            dict(
                name="Sonnenkraut Ecovillage", ambassador="luna@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_ECOVILLAGE, status=Community.COMMUNITY_STATUS_ESTABLISHED,
                vision="A thriving mess of vegetables, opinions, and mostly-functional compost toilets.",
                description="Est. long enough ago that nobody remembers who planted the first zucchini, or why so many.",
                accomodation="Couch, tent spot, or a yurt if you don't mind the resident spider.",
                inhabitants=14, children=3, max_guests=6,
                location_name="Görlitz, Germany", point=(14.9857, 51.1642),
            ),
            dict(
                name="Kombucha Commune", ambassador="mireille@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_COMUNE, status=Community.COMMUNITY_STATUS_STARTING,
                vision="Everything ferments eventually — vegetables, ideas, minor disagreements about chores.",
                description="Three years in, still arguing about the chore wheel, deeply in love with our SCOBYs.",
                accomodation="Guest room available, SCOBY hotel viewing included at no extra charge.",
                inhabitants=7, children=1, max_guests=3,
                location_name="Ariège, France", point=(1.6069, 42.9622),
            ),
            dict(
                name="Barefoot Bureaucracy House Project", ambassador="sam@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_HOUSEPROJECT, status=Community.COMMUNITY_STATUS_ESTABLISHED,
                vision="Consensus decisions, laminated meeting agendas, and surprisingly good soup.",
                description="We turned a old bureaucracy building's paperwork obsession into a well-run household.",
                accomodation="Spare room upstairs. Please read the house agreement (it's laminated, we're serious).",
                inhabitants=9, children=0, max_guests=2,
                location_name="Utrecht, Netherlands", point=(5.1214, 52.0907),
                # The laminated sign on the door says visitors are welcome
                location_public=True,
            ),
            dict(
                name="Three Goats and a Dream Farm", ambassador="diego@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_FARM, status=Community.COMMUNITY_STATUS_ESTABLISHED,
                vision="Regenerative grazing, mud architecture, and goats who run the place in all but name.",
                description="Started with a dream and one goat. Now three goats, still one dream, more mud.",
                accomodation="Bring your own boots. The goats will judge them regardless.",
                inhabitants=5, children=0, max_guests=4,
                location_name="Extremadura, Spain", point=(-6.3372, 39.4750),
            ),
            dict(
                name="Cacao Tierra Viva", ambassador="valeria@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_FARM, status=Community.COMMUNITY_STATUS_ESTABLISHED,
                vision="Cacao under the shade of the old forest, and the forest staying old.",
                description="Six families growing cacao, bananas and arguments about fermentation boxes, at the edge of the rainforest.",
                accomodation="Hammocks on the drying deck. The howler monkeys are the alarm clock, at 4:30.",
                inhabitants=17, children=6, max_guests=5,
                location_name="Puerto Viejo de Talamanca, Costa Rica", point=(-82.7539, 9.6560),
            ),
            dict(
                name="The Someday Ecovillage (Still Just a WhatsApp Group)", ambassador="ana@ecobasa.demo",
                type=Community.COMMUNITY_TYPE_PROJECT, status=Community.COMMUNITY_STATUS_PLANNING,
                vision="Land, community, purpose — we're 90% vision board, 10% actual plan.",
                description="47 members strong. Zero hectares acquired. Group chat activity: extremely high.",
                accomodation="TBD, pending literally any land at all.",
                inhabitants=None, children=None, max_guests=None,
                location_name="", point=None,
            ),
        ]

        communities = {}
        for spec in specs:
            defaults = {
                "ambassador": users[spec["ambassador"]],
                "type": spec["type"],
                "status": spec["status"],
                "vision": spec["vision"],
                "description": spec["description"],
                "accomodation": spec["accomodation"],
                "inhabitants": spec["inhabitants"],
                "children": spec["children"],
                "max_guests": spec["max_guests"],
                "location_name": spec["location_name"],
                "location": Point(*spec["point"], srid=4326) if spec["point"] else None,
            }
            community, _created = Community.objects.get_or_create(
                name=spec["name"], defaults=defaults,
            )
            # Also on older demo data
            country = COUNTRY_OF_PLACE.get(spec["location_name"])
            if country and not community.country:
                community.country = country
                community.save(update_fields=["country"])
            if community.location_public != spec.get("location_public", False):
                community.location_public = spec.get("location_public", False)
                community.save(update_fields=["location_public"])
            communities[spec["name"]] = community
        return communities

    def _seed_members(self, users, communities):
        """A few members besides the ambassadors, and membership applications: two
        waiting (applying together), one invited to visit, and one accepted from someone
        who lives there."""
        self.stdout.write("Seeding members…")
        members = {
            "Sonnenkraut Ecovillage": ["bjorn@ecobasa.demo", "nils@ecobasa.demo"],
            "Kombucha Commune": ["jules@ecobasa.demo"],
            "The Someday Ecovillage (Still Just a WhatsApp Group)": ["freja@ecobasa.demo", "sam@ecobasa.demo"],
        }
        for name, emails in members.items():
            for email in emails:
                if not communities[name].memberships.filter(user=users[email]).exists():
                    Membership.objects.create(community=communities[name], user=users[email])
        applications = [
            ("Sonnenkraut Ecovillage", "jules@ecobasa.demo", Match.STATUS_PENDING, Membership.STAGE_APPLICATION,
             "I've visited twice for the harvest and I'd love to stay for good. I bring fermenting jars and patience."),
            ("Sonnenkraut Ecovillage", "mireille@ecobasa.demo", Match.STATUS_PENDING, Membership.STAGE_APPLICATION,
             "Jules and I would come with our two kids. I teach music and I'd love to start a choir."),
            ("Sonnenkraut Ecovillage", "valeria@ecobasa.demo", Match.STATUS_ACCEPTED, Membership.STAGE_VISIT,
             "Your seed library is why I found you. I'd like to come for a few weeks and see if we fit."),
            ("Three Goats and a Dream Farm", "valeria@ecobasa.demo", Match.STATUS_ACCEPTED, Membership.STAGE_MEMBER,
             "I helped with the mud house last spring. The goats already treat me like family."),
        ]
        for name, email, status, stage, message in applications:
            community, user = communities[name], users[email]
            if community.memberships.filter(user=user).exists():
                continue
            membership = Membership.objects.create(community=community, user=user, stage=stage)
            match = Match(from_user=user, recipient=community.ambassador, message=message, status=status, location_type="")
            match.target = membership
            match.save()
            membership.match = match
            membership.save(update_fields=["match"])
            if stage == Membership.STAGE_VISIT:
                # Invited to visit, with days the ambassador suggests
                start = timezone.make_aware(datetime.combine(timezone.localdate() + timedelta(days=24), datetime_time()))
                MatchMessage.objects.create(
                    match=match, sender=community.ambassador, status_to=Match.STATUS_ACCEPTED,
                    body="We'd love to meet you. The harvest weeks are a good time to see how we live.",
                    counter_stay_from=start, counter_stay_to=start + timedelta(days=14),
                )

        # Some show their offers and skills on the community page
        Membership.objects.filter(
            community=communities["Sonnenkraut Ecovillage"], user__email__in=["luna@ecobasa.demo", "bjorn@ecobasa.demo"],
        ).update(shows_offers=True)
        Membership.objects.filter(community=communities["Kombucha Commune"]).update(shows_offers=True)
        # The ambassador invited someone, who hasn't answered yet
        community, person = communities["Kombucha Commune"], users["freja@ecobasa.demo"]
        if not community.memberships.filter(user=person).exists():
            membership = Membership.objects.create(community=community, user=person, stage=Membership.STAGE_APPLICATION)
            match = Match(
                from_user=community.ambassador, recipient=person, location_type="",
                message="You've fed our SCOBYs all summer. Want to stay and argue about the chore wheel with us?",
            )
            match.target = membership
            match.save()
            membership.match = match
            membership.save(update_fields=["match"])

    def _seed_how_we_live(self, communities):
        """How the communities live, filled in differently, for the filters on the map."""
        self.stdout.write("Seeding how communities live…")
        lives = {
            "Sonnenkraut Ecovillage": dict(
                looking_for_members=True, kitchen=[Community.KITCHEN_VEGETARIAN], private_kitchens=True,
                children_welcome=Community.CHILDREN_WELCOME, pets=Community.PETS_ASK,
                currency="EUR", buy_in=12000, buy_in_kind=Community.BUY_IN_SHARES, monthly_contribution=350,
                work_hours=12, decision_making=Community.DECISIONS_CONSENT, income_sharing=Community.INCOME_SHARING_NONE,
                trial_months=12, languages=["de", "en"],
                animals="Chickens for eggs, bees for honey. Nobody slaughters here; meat cooked at home stays in the private kitchens.",
                exit_terms="Your shares are paid back within two years after you leave, as the cooperative's statutes say.",
                house_agreements="No cars inside the village. Guests can stay up to two weeks, longer after asking the plenum. Quiet after 22:00.",
            ),
            "Kombucha Commune": dict(
                looking_for_members=True, kitchen=[Community.KITCHEN_VEGAN, Community.KITCHEN_GLUTEN_FREE, Community.KITCHEN_SUGAR_FREE],
                children_welcome=Community.CHILDREN_NO_ROOM,
                pets=Community.PETS_NONE, work_hours=20, decision_making=Community.DECISIONS_CONSENSUS,
                income_sharing=Community.INCOME_SHARING_FULLY, trial_months=6, languages=["fr", "en"],
                house_agreements="Shared purse, shared chores (yes, the wheel). No alcohol in the common rooms.",
            ),
            "Barefoot Bureaucracy House Project": dict(
                kitchen=[Community.KITCHEN_ANY], private_kitchens=True,
                buy_in=2000, buy_in_kind=Community.BUY_IN_FOUNDATION,
                children_welcome=Community.CHILDREN_ADULTS_ONLY,
                pets=Community.PETS_WELCOME, currency="EUR", monthly_contribution=480, work_hours=4,
                decision_making=Community.DECISIONS_MAJORITY, income_sharing=Community.INCOME_SHARING_NONE,
                languages=["nl", "en"], statutes_url="https://example.org/barefoot-bureaucracy/house-agreement",
            ),
            "Three Goats and a Dream Farm": dict(
                kitchen=[Community.KITCHEN_ANY], pets=Community.PETS_WELCOME, decision_making=Community.DECISIONS_DOOCRACY,
                currency="EUR", buy_in=8000, buy_in_kind=Community.BUY_IN_RENT_TO_OWN,
                exit_terms="What you paid in counts towards your share of the farm; leave and it's paid back over three years.",
                languages=["es", "en"],
                animals="Three goats for milk and cheese, a dozen hens. We slaughter old hens ourselves, once a year, together.",
            ),
            "Cacao Tierra Viva": dict(
                looking_for_members=True, kitchen=[Community.KITCHEN_ANY, Community.KITCHEN_LACTOSE_FREE],
                children_welcome=Community.CHILDREN_WELCOME,
                pets=Community.PETS_WELCOME, currency="USD", buy_in=3000, buy_in_kind=Community.BUY_IN_LOAN,
                work_hours=25, decision_making=Community.DECISIONS_COUNCIL, income_sharing=Community.INCOME_SHARING_PARTLY,
                trial_months=3, languages=["es", "en"],
                exit_terms="The loan is paid back in full within six months of leaving.",
            ),
        }
        for name, fields in lives.items():
            Community.objects.filter(pk=communities[name].pk).update(**fields)

    def _seed_onboarding(self, communities):
        """Two onboarding processes: a thorough one and a short one."""
        self.stdout.write("Seeding onboarding processes…")
        processes = {
            "Sonnenkraut Ecovillage": dict(
                modules=["motivation", "conflict", "finances", "everyday", "family", "commitments"],
                off=["other_communities", "debts"],
                types={"feedback": onboarding.INFO},
                required=["why_here", "conflict_story"],
                notes={"school": "The village school is a Freie Schule, ten minutes by bike."},
                own=[("Which of our working groups would you like to join first?", onboarding.TEXT, onboarding.INFO)],
                after_visit="After your visit you start a trial year. Halfway through we sit together and see how it feels; "
                            "at the end the plenum decides by consent. Then you buy your cooperative shares.",
            ),
            "Kombucha Commune": dict(
                modules=["motivation", "everyday"],
                off=["community_meaning"],
                own=[("Have you ever brewed anything?", onboarding.YES_NO, onboarding.INFO),
                     ("How do you feel about a shared purse?", onboarding.TEXT, onboarding.DISCUSSION)],
                after_visit="Six months of trial living, then we decide together, in consensus.",
            ),
        }
        for name, process in processes.items():
            community = communities[name]
            if community.onboarding_questions.exists():
                continue
            for module in onboarding.MODULES:
                if module.key not in process["modules"]:
                    continue
                for question in module.questions:
                    if question.key in process.get("off", []):
                        continue
                    OnboardingQuestion.objects.create(
                        community=community, key=question.key, position=onboarding.POSITIONS[question.key],
                        type=process.get("types", {}).get(question.key, question.type),
                        required=question.key in process.get("required", []),
                        note=process.get("notes", {}).get(question.key, ""),
                    )
            for position, (text, kind, type) in enumerate(process["own"], start=len(onboarding.POSITIONS)):
                OnboardingQuestion.objects.create(community=community, text=text, answer_kind=kind, type=type, position=position)
            Community.objects.filter(pk=community.pk).update(after_visit=process["after_visit"])

        # The open applications there went through it
        replies = {
            "why_here": "I helped at your harvest last year and never quite left in my head.",
            "conflict_story": "Our flat share argued about the heating for a winter. A mediator helped; we still meet for dinner.",
            "give_get": "Carpentry and patience. I hope for people to grow old with.",
        }
        for name in processes:
            community = Community.objects.get(name=name)
            for membership in community.memberships.filter(
                stage__in=[Membership.STAGE_APPLICATION, Membership.STAGE_VISIT], application=None,
            ).exclude(
                match__recipient=F("user"),
            ):
                answers = [{
                    "key": question.key, "type": question.type, "kind": question.kind, "text": question.shown_text,
                    "sensitive": question.sensitive,
                    "answer": True if question.type == onboarding.MUST_MATCH
                    else replies.get(question.key) if question.type == onboarding.INFO else None,
                } for question in community.onboarding()]
                MembershipApplication.objects.create(membership=membership, answers=answers, consented_at=membership.created_at)

        # Jules and Mireille apply together, with their children, and ask Jules's mother too
        community = Community.objects.get(name="Sonnenkraut Ecovillage")
        applications = list(MembershipApplication.objects.filter(
            membership__community=community, membership__user__email__in=["jules@ecobasa.demo", "mireille@ecobasa.demo"],
        ).select_related("membership__user"))
        if len(applications) == 2 and not any(application.family_id for application in applications):
            family = Family.objects.create(community=community, children=[6, 9], invited=["odile.arnaud@example.org"])
            for application in applications:
                other = next(each for each in applications if each is not application)
                for answer in application.answers:
                    if answer["key"] == "who":
                        answer["answer"] = {"together": [other.membership.user.name, *family.invited], "children": family.children}
                application.family = family
                application.save(update_fields=["answers", "family"])

    # ── Listings ─────────────────────────────────────────────────────────

    def _seed_listings(self, users):
        self.stdout.write("Seeding listings…")
        specs = [
            dict(
                title="Zucchini", type="offer",
                owner="luna@ecobasa.demo",
                description="17 kg of surplus zucchini (please, we beg you). They will not stop. "
                            "We have tried everything. Take them, we have more.",
                image="zucchini.jpg", quantity=17, unit="kg", kind=Listing.KIND_FOOD,
            ),
            dict(
                title="Slightly judgmental goat, free to a good home", type="offer",
                owner="bjorn@ecobasa.demo", category="animals",
                description="Comes with opinions about your fence height. Excellent weeder, terrible listener.",
                image="goat.jpg",
            ),
            dict(
                title="Kombucha SCOBY", type="offer",
                owner="mireille@ecobasa.demo",
                description="Comes with a 45-minute lecture on gut health. The lecture is technically "
                            "optional. The SCOBY is not.",
                image="kombucha.jpg", kind=Listing.KIND_FOOD,
            ),
            dict(
                title="Wheelbarrow", type="wish",
                owner="diego@ecobasa.demo", kind=Listing.KIND_TOOL,
                description="Desperately seeking one with actual working wheels. Ours now travels "
                            "exclusively in gentle, tragic circles.",
            ),
            dict(
                title="Printer", type="wish",
                owner="sam@ecobasa.demo", kind=Listing.KIND_TOOL,
                description="One that isn't possessed by a bureaucratic demon. Ours only prints when "
                            "it senses fear. We are all very afraid.",
            ),
            dict(
                title="Yoga mat", type="offer",
                owner="ana@ecobasa.demo", kind=Listing.KIND_MATERIAL, quantity=4, unit="pieces",
                description="Hand-me-downs, only slightly haunted. Previous owner achieved great inner "
                            "peace, then moved to Bali. Mats remain.",
            ),
            dict(
                title="Scaffolding", type="wish",
                owner="luna@ecobasa.demo", kind=Listing.KIND_TOOL,
                description="To fix our leaning composting toilet. It has a nice view for now. That "
                            "will not last much longer.",
            ),
            dict(
                title="Firewood", type="offer",
                owner="bjorn@ecobasa.demo", kind=Listing.KIND_MATERIAL, quantity=3, unit="m3",
                description="Chopped with more enthusiasm than technique. Sizes range from 'kindling' "
                            "to 'geological event'. Burns fine either way.",
            ),
            dict(
                title="Wish: someone who understands sourdough starters better than my ex", type="wish",
                owner="mireille@ecobasa.demo", kind=Listing.KIND_KNOWLEDGE,
                description="Low bar. My ex thought 'discard' meant throwing away the whole jar.",
            ),
            dict(
                title="Box of permaculture books, mild goat-chew damage", type="offer",
                owner="diego@ecobasa.demo", category="books-learning",
                description="Chapter on fencing is unfortunately the most eaten. Ironic, the goats thought so too.",
            ),
        ]

        for spec in specs:
            owner = users[spec["owner"]]
            listing, created = Listing.objects.get_or_create(
                title=spec["title"], owner=owner,
                defaults={
                    "type": spec["type"],
                    "kind": spec.get("kind", Listing.KIND_OTHER),
                    "description": spec["description"],
                    **{key: spec[key] for key in ("quantity", "unit") if key in spec},
                },
            )
            # Also on older demo data
            _as_the_form_would(listing, spec.get("kind", Listing.KIND_OTHER), spec.get("category"))
            if spec.get("image") and not listing.image:
                _seed_image(listing.image, spec["image"])
                listing.save(update_fields=["image"])

    def _thing(self, holder, type, kind, title, category=None, **fields):
        """A thing a person or community offers or wishes for, by its title."""
        holder_fields = (
            {"community": holder} if isinstance(holder, Community) else {"owner": holder, "community": None}
        )
        listing, created = Listing.objects.get_or_create(
            title=title, type=type, event=None, **holder_fields, defaults={"kind": kind, **fields},
        )
        _as_the_form_would(listing, kind, category)
        return listing, created

    def _seed_seeds_and_plants(self, users, communities):
        """Seeds and plants in every form they are passed on in, temperate to tropical: the
        crop is the title, as the form only takes one from the vocabulary."""
        self.stdout.write("Seeding seeds & plants…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, sam, ana = users["diego@ecobasa.demo"], users["sam@ecobasa.demo"], users["ana@ecobasa.demo"]
        valeria = users["valeria@ecobasa.demo"]
        last_year = timezone.localdate().year - 1
        OFFER, WISH, SEEDS_PLANTS = Listing.TYPE_OFFER, Listing.TYPE_WISH, Listing.KIND_SEEDS_PLANTS
        specs = [
            # (holder, type, crop, fields)
            (luna, OFFER, "Beefsteak tomato", dict(
                variety="Ochsenherz", plant_form=Listing.PLANT_FORM_SEEDS, harvest_year=last_year,
                open_pollinated=True, quantity=12, unit="packets",
                description="Saved from the one tomato plant the zucchini didn't smother.")),
            (mireille, OFFER, "Fig", dict(
                variety="Ronde de Bordeaux", plant_form=Listing.PLANT_FORM_CUTTING, hardiness_zone=7,
                quantity=10, unit="pieces",
                description="Rooted in a jar on the windowsill, next to the SCOBYs. They get along.")),
            (bjorn, OFFER, "Apple", dict(
                variety="Boskoop", plant_form=Listing.PLANT_FORM_SCION, hardiness_zone=4, quantity=20, unit="pieces",
                description="Cut in January from a tree older than my banking career, and far more useful.")),
            (bjorn, OFFER, "Rhubarb", dict(
                plant_form=Listing.PLANT_FORM_OFFSHOOT, hardiness_zone=3, quantity=4, unit="pieces",
                description="Divided with a spade and an apology.")),
            (ana, OFFER, "Jerusalem artichoke", dict(
                plant_form=Listing.PLANT_FORM_TUBER, quantity=3, unit="kg",
                description="Plant them once, have them forever. Like the WhatsApp group.")),
            (communities["Sonnenkraut Ecovillage"], OFFER, "Seed potato", dict(
                variety="Linda", plant_form=Listing.PLANT_FORM_TUBER, quantity=20, unit="kg",
                description="An old variety, kept going by the village since a seed company dropped it.")),
            (valeria, OFFER, "Moringa", dict(
                plant_form=Listing.PLANT_FORM_SEEDS, harvest_year=last_year, open_pollinated=True,
                quantity=30, unit="packets",
                description="The tree grows faster than the monkeys can steal its pods. Barely.")),
            (valeria, OFFER, "Cacao", dict(
                variety="Criollo", plant_form=Listing.PLANT_FORM_YOUNG_PLANT, hardiness_zone=11, quantity=6,
                unit="pieces", description="Six months old, already sulking whenever it drops below 20 °C.")),
            (diego, WISH, "Moringa", dict(
                plant_form=Listing.PLANT_FORM_YOUNG_PLANT, hardiness_zone=9,
                description="For the sunny wall. The goats have promised to leave it alone (they lie).")),
            (sam, WISH, "Runner bean", dict(
                plant_form=Listing.PLANT_FORM_SEEDS, open_pollinated=True,
                description="Open-pollinated please, so I can save my own and stop asking.")),
            (sam, WISH, "Apple", dict(
                plant_form=Listing.PLANT_FORM_ROOTSTOCK, hardiness_zone=8,
                description="To graft scions onto. I have watched four videos and feel ready.")),
            (valeria, WISH, "Avocado", dict(
                variety="Hass", plant_form=Listing.PLANT_FORM_SCION, hardiness_zone=11,
                description="Our seedlings grow beautifully and fruit terribly. Time for grafting.")),
        ]
        for holder, type, crop, fields in specs:
            self._thing(holder, type, SEEDS_PLANTS, crop, **fields)

        # A seed swap waiting for an answer: Sam asks for two of the twelve packets
        tomatoes = Listing.objects.get(owner=luna, kind=SEEDS_PLANTS, title="Beefsteak tomato")
        match, created = self._get_or_create_match(
            from_user=sam, recipient=luna, target=tomatoes,
            message="Two packets for the balcony? I'll report back on how they fare against the pigeons.",
            location_type=Match.LOC_CUSTOM, proposed_location="By post",
        )
        if created:
            Contribution.objects.filter(match=match, listing=tomatoes).update(quantity=2)
        self._notify(recipient=luna, actor=sam, tag=Notification.TAG_REQUESTED, match=match)

    def _seed_community_photos(self, communities):
        self.stdout.write("Seeding community photos…")
        specs = [
            ("Sonnenkraut Ecovillage", "permaculture_garden.jpg"),
            ("Kombucha Commune", "community_garden.jpg"),
            ("Three Goats and a Dream Farm", "cob_hut.jpg"),
        ]
        for community_name, filename in specs:
            community = communities[community_name]
            if community.photos.exists():
                continue
            photo = CommunityPhoto(community=community)
            _seed_image(photo.image, filename)
            photo.save()

    # ── Skills ───────────────────────────────────────────────────────────

    def _seed_skills(self):
        self.stdout.write("Seeding skills…")
        names = [
            "Permaculture Design", "Natural Building", "Beekeeping", "Bread Baking",
            "Yoga", "Herbal Medicine", "Nonviolent Communication",
            "Solar Panel Installation", "Woodworking", "Fermentation", "Language Teaching",
        ]
        skills = {}
        for name in names:
            skill, _created = Skill.objects.get_or_create(name=name)
            skills[name] = skill
        return skills

    def _seed_user_skills(self, users, skills):
        self.stdout.write("Seeding user skills…")
        specs = [
            ("luna@ecobasa.demo", "Permaculture Design", Listing.LEVEL_EXPERT,
             "Can diagnose a struggling food forest from across the road."),
            ("luna@ecobasa.demo", "Nonviolent Communication", Listing.LEVEL_ADVANCED,
             "Mostly used on the chore wheel disputes."),
            ("bjorn@ecobasa.demo", "Woodworking", Listing.LEVEL_INTERMEDIATE,
             "Furniture is sturdy. Aesthetics are 'rustic', we've decided."),
            ("bjorn@ecobasa.demo", "Beekeeping", Listing.LEVEL_BEGINNER,
             "The bees mostly tolerate me. I consider this a professional relationship."),
            ("mireille@ecobasa.demo", "Fermentation", Listing.LEVEL_EXPERT,
             "SCOBY whisperer. Ask about the hotel. Please ask about the hotel."),
            ("mireille@ecobasa.demo", "Bread Baking", Listing.LEVEL_ADVANCED,
             "Starter has a name and, allegedly, a personality."),
            ("diego@ecobasa.demo", "Natural Building", Listing.LEVEL_ADVANCED,
             "Mud, straw, stubbornness. In that order of importance."),
            ("diego@ecobasa.demo", "Yoga", Listing.LEVEL_BEGINNER,
             "The goats don't judge my downward dog. Everyone else does."),
            ("sam@ecobasa.demo", "Solar Panel Installation", Listing.LEVEL_INTERMEDIATE,
             "Can wire a panel. Cannot, yet, defeat the printer."),
            ("sam@ecobasa.demo", "Herbal Medicine", Listing.LEVEL_BEGINNER,
             "Mostly just tea so far. Ambitious about the future."),
            ("ana@ecobasa.demo", "Yoga", Listing.LEVEL_ADVANCED,
             "Can hold a pose longer than the WhatsApp group can hold a decision."),
            ("ana@ecobasa.demo", "Nonviolent Communication", Listing.LEVEL_INTERMEDIATE,
             "Still working on applying it to group-chat land debates."),
        ]
        for email, skill_name, level, desc in specs:
            Listing.objects.get_or_create(
                owner=users[email], community=None, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL,
                skill=skills[skill_name], defaults={"level": level, "description": desc},
            )
        # Language teaching says which languages, and meets the learners of one of them
        for email, languages, desc in (
            ("luna@ecobasa.demo", ["de", "en"], "German for the neighbours across the bridge, mostly while weeding."),
            ("mireille@ecobasa.demo", ["fr"], "French for people who think they can't learn French. Conversation over sauerkraut."),
        ):
            Listing.objects.get_or_create(
                owner=users[email], community=None, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL,
                skill=skills["Language Teaching"], defaults={"languages": languages, "description": desc},
            )

    def _seed_community_skills(self, communities, skills):
        self.stdout.write("Seeding community skills…")
        specs = [
            ("Sonnenkraut Ecovillage", "Permaculture Design",
             "Full food forest tour, zucchini samples guaranteed."),
            ("Sonnenkraut Ecovillage", "Beekeeping",
             "Hands-on, mostly-safe introduction to our four hives."),
            ("Kombucha Commune", "Fermentation",
             "SCOBY hotel tour included. Lecture length may vary."),
            ("Kombucha Commune", "Bread Baking",
             "Sourdough, taught by a starter with strong opinions."),
            ("Three Goats and a Dream Farm", "Natural Building",
             "Mud walls, straw roofs, and unsolicited goat supervision."),
            ("Barefoot Bureaucracy House Project", "Solar Panel Installation",
             "Learn to wire a panel. Printer exorcism not included."),
        ]
        for community_name, skill_name, desc in specs:
            Listing.objects.get_or_create(
                community=communities[community_name], event=None, type=Listing.TYPE_OFFER,
                kind=Listing.KIND_SKILL, skill=skills[skill_name], defaults={"description": desc},
            )

    def _seed_skill_wishes(self, users, communities, skills):
        self.stdout.write("Seeding skill wishes…")
        user_specs = [
            ("bjorn@ecobasa.demo", "Fermentation", Listing.LEVEL_BEGINNER,
             "I want my sauerkraut to stop trying to kill me."),
            ("sam@ecobasa.demo", "Natural Building", Listing.LEVEL_BEGINNER,
             "So I can build a shed that isn't just spite and duct tape."),
        ]
        for email, skill_name, level, desc in user_specs:
            Listing.objects.get_or_create(
                owner=users[email], community=None, type=Listing.TYPE_WISH, kind=Listing.KIND_SKILL,
                skill=skills[skill_name], defaults={"level": level, "description": desc},
            )
        Listing.objects.get_or_create(
            owner=users["ida@ecobasa.demo"], community=None, type=Listing.TYPE_WISH, kind=Listing.KIND_SKILL,
            skill=skills["Language Teaching"],
            defaults={"languages": ["de"], "description": "Enough German to argue about bike gears with the people across the river."},
        )

        community_specs = [
            ("Three Goats and a Dream Farm", "Nonviolent Communication",
             "So goat-ownership disputes stop requiring a formal mediator."),
            ("The Someday Ecovillage (Still Just a WhatsApp Group)", "Permaculture Design",
             "So we have literally any plan at all, beyond 'vibes'."),
        ]
        for community_name, skill_name, desc in community_specs:
            # A community looks for people with the skill: helping hands with it
            Listing.objects.get_or_create(
                community=communities[community_name], event=None, type=Listing.TYPE_WISH,
                kind=Listing.KIND_HANDS, skill=skills[skill_name], defaults={"description": desc},
            )

    # ── Matches, messages, volunteer details, notifications ─────────────

    def _get_or_create_match(self, from_user, recipient, target, **defaults):
        ct = ContentType.objects.get_for_model(target)
        # A tour visit to the same host is another match (tours.Stop.visit_match)
        match, created = Match.objects.filter(tour_stop__isnull=True).get_or_create(
            from_user=from_user, recipient=recipient,
            content_type=ct, object_id=str(target.pk),
            defaults=defaults,
        )
        if created and isinstance(target, Listing):
            # What the exchange is about is part of it (and covers it, once accepted)
            Contribution.objects.create(match=match, listing=target)
        return match, created

    def _notify(self, recipient, actor, tag, match=None, verb="", is_read=False, age_days=0):
        # Notifications about a match build their text from tag + match at display time;
        # `verb` is only the stored fallback copy.
        notification, created = Notification.objects.get_or_create(
            recipient=recipient, actor=actor, tag=tag, match=match,
            defaults={"link": match.get_absolute_url() if match else "", "is_read": is_read},
        )
        if created:
            notification.verb = verb or notification.text[:255]
            notification.save(update_fields=["verb"])
            if age_days:
                Notification.objects.filter(pk=notification.pk).update(
                    created_at=timezone.now() - timedelta(days=age_days)
                )
        return notification

    def _seed_matches_and_notifications(self, users, communities):
        self.stdout.write("Seeding matches, messages & notifications…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, sam, ana = users["diego@ecobasa.demo"], users["sam@ecobasa.demo"], users["ana@ecobasa.demo"]

        zucchini = Listing.objects.get(title="Zucchini", owner=luna)
        starter_wish = Listing.objects.get(title__startswith="Wish: someone who understands sourdough", owner=mireille)
        luna_permaculture = Listing.objects.get(owner=luna, type="offer", kind=Listing.KIND_SKILL, skill__name="Permaculture Design")
        kombucha_fermentation = Listing.objects.get(
            community=communities["Kombucha Commune"], event=None, type="offer", skill__name="Fermentation",
        )
        bjorn_fermentation_wish = Listing.objects.get(owner=bjorn, type="wish", skill__name="Fermentation")
        three_goats_farm = communities["Three Goats and a Dream Farm"]

        # 1. Listing offer target — accepted: Björn takes 3 of the 17 kg (his reference
        #    about it is written after this exchange)
        match1, created1 = self._get_or_create_match(
            from_user=bjorn, recipient=luna, target=zucchini,
            message="I'll trade you one (1) slightly judgmental goat for a fair share of that zucchini haul.",
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created1:
            Contribution.objects.filter(match=match1, listing=zucchini).update(quantity=3)
            MatchMessage.objects.create(
                match=match1, sender=luna, body="Keep the goat. Take as much as you can carry.",
                status_to=Match.STATUS_ACCEPTED,
            )
            Match.objects.filter(pk=match1.pk).update(
                status=Match.STATUS_ACCEPTED, created_at=timezone.now() - timedelta(days=9),
                responded_at=timezone.now() - timedelta(days=8),
            )
        self._notify(
            recipient=luna, actor=bjorn, tag=Notification.TAG_REQUESTED,
            match=match1, is_read=True, age_days=9,
        )
        self._notify(
            recipient=bjorn, actor=luna, tag=Notification.TAG_ACCEPTED,
            match=match1, is_read=True, age_days=8,
        )

        # 2. Listing wish target — accepted, with a small conversation
        match2, created2 = self._get_or_create_match(
            from_user=ana, recipient=mireille, target=starter_wish,
            message="I've been told my starter has strong opinions but ultimately works. Interested?",
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created2:
            Match.objects.filter(pk=match2.pk).update(created_at=timezone.now() - timedelta(days=5))
            MatchMessage.objects.create(match=match2, sender=mireille, body="Does it argue back? Mine does.")
            MatchMessage.objects.create(match=match2, sender=ana, body="Only on Tuesdays.")
            MatchMessage.objects.create(
                match=match2, sender=mireille, body="Sold.", status_to=Match.STATUS_ACCEPTED,
            )
            match2.status = Match.STATUS_ACCEPTED
            match2.responded_at = timezone.now() - timedelta(days=4)
            match2.save()
        self._notify(
            recipient=ana, actor=mireille, tag=Notification.TAG_ACCEPTED,
            match=match2, is_read=True, age_days=4,
        )
        self._notify(
            recipient=mireille, actor=ana, tag=Notification.TAG_MESSAGE,
            match=match2, is_read=True, age_days=5,
        )

        # 3. A person's skill — declined
        match3, created3 = self._get_or_create_match(
            from_user=sam, recipient=luna, target=luna_permaculture,
            message="Any chance of a permaculture design session for our house project's back garden?",
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created3:
            Match.objects.filter(pk=match3.pk).update(created_at=timezone.now() - timedelta(days=6))
            MatchMessage.objects.create(
                match=match3, sender=luna,
                body="Sorry, fully booked lecturing the zucchini this month. Try me in spring?",
                status_to=Match.STATUS_DECLINED,
            )
            match3.status = Match.STATUS_DECLINED
            match3.responded_at = timezone.now() - timedelta(days=5)
            match3.save()
        self._notify(
            recipient=sam, actor=luna, tag=Notification.TAG_DECLINED,
            match=match3, age_days=5,
        )

        # 4. A community's skill — counter-proposed
        match4, created4 = self._get_or_create_match(
            from_user=diego, recipient=mireille, target=kombucha_fermentation,
            message="Could I swing by this weekend to learn the fermentation basics?",
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created4:
            Match.objects.filter(pk=match4.pk).update(created_at=timezone.now() - timedelta(days=1))
            MatchMessage.objects.create(
                match=match4, sender=mireille,
                body="This weekend the SCOBY hotel is fully booked (long story). Next week instead?",
                status_to=Match.STATUS_COUNTER,
                counter_location_type=Match.LOC_YOUR_PLACE,
                counter_date=timezone.now() + timedelta(days=9),
            )
            match4.status = Match.STATUS_COUNTER
            match4.save()
        self._notify(
            recipient=diego, actor=mireille, tag=Notification.TAG_COUNTER,
            match=match4, age_days=1,
        )

        # 5. A wish to learn a skill — pending
        match5, created5 = self._get_or_create_match(
            from_user=mireille, recipient=bjorn, target=bjorn_fermentation_wish,
            message="I can save your sauerkraut. No lecture required. Okay — maybe a small one.",
            location_type=Match.LOC_MY_PLACE,
        )
        self._notify(
            recipient=bjorn, actor=mireille, tag=Notification.TAG_REQUESTED,
            match=match5,
        )

        # 6. Community target (volunteering) — accepted, with StayDetails
        match6, created6 = self._get_or_create_match(
            from_user=sam, recipient=diego, target=three_goats_farm,
            message="Could I come volunteer for a couple of weeks? Happy to help with the solar setup.",
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created6:
            Match.objects.filter(pk=match6.pk).update(created_at=timezone.now() - timedelta(days=10))
            StayDetails.objects.get_or_create(
                match=match6,
                defaults={
                    "volunteer_mode": "offer",
                    "stay_from": timezone.now() + timedelta(days=14),
                    "stay_to": timezone.now() + timedelta(days=28),
                    "practice_skills": "Natural Building, Yoga",
                    "practice_skill_level": Listing.LEVEL_BEGINNER,
                    "sender_skills": "Solar Panel Installation",
                },
            )
            MatchMessage.objects.create(
                match=match6, sender=diego,
                body="The goats have been informed. They have no objections (they never do, until they do).",
                status_to=Match.STATUS_ACCEPTED,
            )
            match6.status = Match.STATUS_ACCEPTED
            match6.responded_at = timezone.now() - timedelta(days=9)
            match6.save()
        self._notify(
            recipient=sam, actor=diego, tag=Notification.TAG_ACCEPTED,
            match=match6, is_read=True, age_days=9,
        )

        # Skill nudge — no actor, just a system-ish prompt
        self._notify(
            recipient=bjorn, actor=None, tag=Notification.TAG_SKILL_NUDGE, verb=str(SKILL_NUDGE_TEXT),
            age_days=3,
        )

    # ── Lending, and a public good ───────────────────────────────────────

    def _loan(self, borrower, listing, first_day, last_day, status, message, from_time=None, until_time=None):
        """A request to borrow a thing to lend, from first_day until last_day (days from
        today), by the hour with times."""
        lender = listing.manager
        match, created = self._get_or_create_match(
            from_user=borrower, recipient=lender, target=listing, message=message,
            location_type=Match.LOC_YOUR_PLACE,
        )
        if created:
            today = timezone.localdate()
            starts_at, ends_at = loan_span(
                today + timedelta(days=first_day), today + timedelta(days=last_day), from_time, until_time,
            )
            Loan.objects.create(match=match, starts_at=starts_at, ends_at=ends_at)
            if status == Match.STATUS_ACCEPTED:
                MatchMessage.objects.create(match=match, sender=lender, body="It's yours for those days.",
                                            status_to=status)
                Match.objects.filter(pk=match.pk).update(status=status, responded_at=timezone.now())
        if status == Match.STATUS_ACCEPTED:
            self._notify(recipient=borrower, actor=lender, tag=Notification.TAG_ACCEPTED, match=match)
        else:
            self._notify(recipient=lender, actor=borrower, tag=Notification.TAG_REQUESTED, match=match)
        return match

    def _seed_lending(self, users, communities):
        """Tools and vehicles to lend (a person's, and a community's car sharing), one to
        borrow, loans by the day and by the hour, vehicles that come with their owner and one
        given away, a public good and food to share."""
        from datetime import time

        self.stdout.write("Seeding things to lend, a public good & food…")
        luna, bjorn, diego = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["diego@ecobasa.demo"]
        sam, ana = users["sam@ecobasa.demo"], users["ana@ecobasa.demo"]
        mireille, ida = users["mireille@ecobasa.demo"], users["ida@ecobasa.demo"]
        sonnenkraut = communities["Sonnenkraut Ecovillage"]
        OFFER, WISH = Listing.TYPE_OFFER, Listing.TYPE_WISH

        ladder, _created = self._thing(
            bjorn, OFFER, Listing.KIND_TOOL, "Ladder", lend=True, quantity=1,
            description="Seven metres, aluminium, survived one goat. Back by dinner time, please.",
        )
        van, _created = self._thing(
            sonnenkraut, OFFER, Listing.KIND_VEHICLE, "Van", lend=True,
            description="The village van. Smells faintly of compost, drives fully of character.",
        )
        self._thing(
            sam, OFFER, Listing.KIND_VEHICLE, "Cargo bike", lend=True,
            description="A bakfiets that has carried three children, a sofa and once, briefly, a goat.",
        )
        self._thing(
            diego, WISH, Listing.KIND_VEHICLE, "Trailer", lend=True,
            description="For one weekend of hauling clay. The trailer will come back browner but loved.",
        )
        # Ride along: the owner comes with it, and drives it, shares the wheel, or needs
        # someone else to drive. Tours looking for a vehicle find them, the pioneer map too.
        self._thing(
            diego, OFFER, Listing.KIND_VEHICLE, "Car", with_driver=True, seats=2,
            description="A small car with a big roof rack. The playlist is not negotiable.",
        )
        self._thing(
            mireille, OFFER, Listing.KIND_VEHICLE, "Campervan", with_driver=True, seats=3, others_may_drive=True,
            description="Sleeps two, smells of sauerkraut, takes the mountain passes slowly but surely.",
        )
        self._thing(
            ana, OFFER, Listing.KIND_VEHICLE, "Van", with_driver=True, seats=5, others_may_drive=True, needs_driver=True,
            description="Six seats, one owner without a licence. I come along and make the coffee; someone else steers.",
        )
        # And one given away for good
        self._thing(
            ida, OFFER, Listing.KIND_VEHICLE, "Bicycle",
            description="An old city bike, freshly mended. Three gears, all of them optimistic.",
        )
        # By the hour, waiting for an answer, and by the day, agreed
        self._loan(luna, ladder, 2, 2, Match.STATUS_PENDING,
                   "Could I borrow the ladder on Saturday morning? The compost toilet roof calls.",
                   from_time=time(9), until_time=time(13))
        self._loan(bjorn, van, 3, 4, Match.STATUS_ACCEPTED,
                   "Could I take the van for two days? Firewood delivery, very enthusiastic.")

        self._thing(
            luna, OFFER, Listing.KIND_FOOD, "Apples", public_good=True, location_public=True,
            location_name="Old railway path, Görlitz", location=Point(14.9712, 51.1718, srid=4326),
            description="Windfall apples along the old railway path. Three old trees nobody owns. "
                        "Bring a bag, leave the wasps their share.",
        )
        # Saved from the bin, past its date and still good; and a wish the apples and
        # the zucchini fit (fruit and vegetables are broader things)
        self._thing(
            ana, OFFER, Listing.KIND_FOOD, "Peanut butter", quantity=24, unit="pieces",
            best_before=timezone.localdate() - timedelta(days=45),
            description="A shop cleared its shelf: 24 jars, a few weeks past the date and still perfectly nutty.",
        )
        self._thing(
            diego, WISH, Listing.KIND_FOOD, "Fruit",
            description="For the jam-making weekend. Bruised, wormy, windfall: all welcome, the pot forgives.",
        )

    # ── Goods around the map ─────────────────────────────────────────────

    def _seed_goods_around(self, users, communities):
        """What comes out of houses taken down (windows, doors, tiles, mirrors, bricks) and
        common goods of every kind, each in a place of its own near its person or community,
        so the map shows every kind of marker spread out. Titles are names from the
        vocabularies, as the form only takes those for tools, materials, vehicles, seeds
        and food; the details are in the description."""
        self.stdout.write("Seeding salvaged and common goods around the map…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, ana, sam = users["diego@ecobasa.demo"], users["ana@ecobasa.demo"], users["sam@ecobasa.demo"]
        valeria = users["valeria@ecobasa.demo"]
        goats, barefoot = communities["Three Goats and a Dream Farm"], communities["Barefoot Bureaucracy House Project"]
        OFFER, WISH = Listing.TYPE_OFFER, Listing.TYPE_WISH
        MATERIAL, TOOL, VEHICLE = Listing.KIND_MATERIAL, Listing.KIND_TOOL, Listing.KIND_VEHICLE
        FOOD, SEEDS_PLANTS, OTHER = Listing.KIND_FOOD, Listing.KIND_SEEDS_PLANTS, Listing.KIND_OTHER
        CHILDREN = Listing.KIND_CHILDREN
        specs = [
            # (holder, type, kind, title, place, (lon, lat), fields)
            (luna, OFFER, MATERIAL, "Wooden window", "Zittau", (14.8072, 50.8962), dict(
                quantity=6, unit="pieces",
                description="From a farmhouse being taken down. Single glazing, lovely old frames, "
                            "ideal for a cold frame or a greenhouse wall.")),
            (luna, OFFER, MATERIAL, "Floor tiles", "Löbau", (14.6770, 51.0990), dict(
                quantity=25, unit="m2",
                description="30 × 30, terracotta-coloured, carefully chiselled off. Some grout still "
                            "attached at no extra charge.")),
            (luna, OFFER, MATERIAL, "Mirror", "Weißwasser", (14.6370, 51.5050), dict(
                quantity=1, unit="pieces",
                description="Big hallway mirror from the same house. Reflects well, judges nobody.")),
            (bjorn, OFFER, MATERIAL, "Reclaimed brick", "Kamenz", (14.0939, 51.2686), dict(
                quantity=800, unit="pieces",
                description="From an old barn wall, mostly cleaned. Bring gloves and a trailer.")),
            (bjorn, OFFER, TOOL, "Pallet breaker", "Hoyerswerda", (14.2489, 51.4376), dict(
                lend=True, quantity=1,
                description="Turns pallets into planks without turning planks into splinters.")),
            (bjorn, OFFER, MATERIAL, "Lamp", "Bischofswerda", (14.1797, 51.1272), dict(
                quantity=3, unit="pieces",
                description="Three enamel ceiling lamps from a closed-down school. Rewired, tested.")),
            (mireille, WISH, MATERIAL, "Glass bottle", "Mirepoix", (1.8733, 43.0878), dict(
                quantity=300, unit="pieces",
                description="For a bottle wall in the fermentation room. Green and brown preferred.")),
            (mireille, OFFER, TOOL, "Tile nippers", "Lavelanet", (1.8481, 42.9311), dict(
                lend=True, quantity=1,
                description="For mosaics out of broken tiles. Comes with a plaster for the first try.")),
            (mireille, WISH, MATERIAL, "Stove tiles", "Saint-Girons", (1.1458, 42.9847), dict(
                description="Rebuilding an old tiled stove. Any colour, as long as they are complete.")),
            (diego, OFFER, MATERIAL, "Roof tile", "Trujillo", (-5.8826, 39.4597), dict(
                quantity=400, unit="pieces",
                description="Old curved clay tiles from a collapsed shed. Some moss, all character.")),
            (diego, OFFER, MATERIAL, "Front door", "Plasencia", (-6.0884, 40.0303), dict(
                quantity=1, unit="pieces",
                description="Solid chestnut, 90 × 210 cm, with the frame. Needs paint and a little love.")),
            (goats, OFFER, VEHICLE, "Tractor", "Navalmoral de la Mata", (-5.5422, 39.8919), dict(
                lend=True,
                description="Older than all three goats together. Starts on the second try, usually.")),
            (ana, OFFER, MATERIAL, "Cork", "Montemor-o-Novo", (-8.2172, 38.6481), dict(
                quantity=200, unit="kg",
                description="Bark offcuts from this year's harvest. Insulation, floats, pin boards.")),
            (ana, OFFER, FOOD, "Olive", "Estremoz", (-7.5906, 38.8441), dict(
                quantity=20, unit="kg",
                description="From the old grove behind the house. Bitter until you cure them.")),
            (ana, OFFER, OTHER, "Sofa", "Beja", (-7.8632, 38.0151), dict(
                category="furniture",
                description="Three-seater, green, seen better decades. Very comfortable for naps.")),
            (sam, OFFER, MATERIAL, "Interior door", "Amersfoort", (5.3878, 52.1561), dict(
                quantity=5, unit="pieces",
                description="Panel doors from a renovation, 83 cm wide, with handles and hinges.")),
            (sam, OFFER, TOOL, "Glass suction lifter", "Zeist", (5.2332, 52.0894), dict(
                lend=True, quantity=1,
                description="Two cups. For carrying old windows and big tiles without dropping them.")),
            (barefoot, OFFER, MATERIAL, "Pallet", "Nieuwegein", (5.0808, 52.0292), dict(
                quantity=30, unit="pieces",
                description="Euro pallets from the house's moving-in. Our upcycling ambitions ran out first.")),
            (sam, OFFER, MATERIAL, "Mineral wool", "Utrecht Lunetten", (5.1370, 52.0610), dict(
                quantity=12, unit="m2",
                description="Leftover rolls from the attic, bought as a lot and over-ordered by a third. "
                            "Wear a mask, it itches like regret.")),
            (bjorn, OFFER, MATERIAL, "Building material leftovers", "Radeberg", (13.9214, 51.1166), dict(
                description="A trailer-load from a junk lot: half bags of screed and plaster, primer, "
                            "skirting boards, cable conduit, two rolls of vapour barrier.")),
            (mireille, OFFER, MATERIAL, "Bathtub", "Pamiers", (1.6108, 43.1164), dict(
                quantity=1, unit="pieces",
                description="Cast iron, clawfoot, heavier than our disagreements. Makes a great pond.")),
            (diego, WISH, MATERIAL, "Hot tub", "Cáceres", (-6.3711, 39.4753), dict(
                description="Or a wooden bathing barrel. For the goats' spa day (and ours).")),
            (valeria, OFFER, MATERIAL, "Bamboo poles", "Cahuita", (-82.8394, 9.7369), dict(
                quantity=40, unit="pieces",
                description="Guadua, cut at the right moon, cured for a year. Four to six metres.")),
            (valeria, WISH, MATERIAL, "Solar panel", "Limón", (-83.0350, 9.9907), dict(
                quantity=2, unit="pieces",
                description="Used ones welcome. For the fridge, and for the monkeys' viewing pleasure.")),
            (valeria, OFFER, FOOD, "Banana", "Manzanillo", (-82.6553, 9.6331), dict(
                quantity=30, unit="kg",
                description="A whole bunch ripened at once. They always do.")),
            (valeria, OFFER, SEEDS_PLANTS, "Papaya", "Hone Creek", (-82.8000, 9.6900), dict(
                plant_form=Listing.PLANT_FORM_SEEDS, harvest_year=timezone.localdate().year - 1,
                open_pollinated=True, quantity=15, unit="packets",
                description="From the sweetest tree in the garden, dried on the porch.")),
            # Children's things: outdoor clothes in a size, and a wish they fit (one size up)
            (luna, OFFER, CHILDREN, "Rain trousers", "Herrnhut", (14.7417, 51.0167), dict(
                size=110, quantity=2,
                description="Two pairs of puddle trousers, patched at the knees where it counts.")),
            (mireille, WISH, CHILDREN, "Outdoor clothing", "Foix", (1.6053, 42.9653), dict(
                size=104, description="For forest kindergarten: rain trousers, a jacket, anything mud-proof.")),
            (bjorn, OFFER, CHILDREN, "Rubber boots", "Pulsnitz", (14.0136, 51.1830), dict(
                size=27, description="Outgrown in one summer, like all the others.")),
            (sam, OFFER, CHILDREN, "Balance bike", "Houten", (5.1683, 52.0283), dict(
                lend=True, quantity=1, description="Wooden, sturdy, survived three siblings.")),
        ]
        for holder, type, kind, title, place, (lon, lat), fields in specs:
            category = fields.pop("category", None)
            self._thing(holder, type, kind, title, category=category, location=Point(lon, lat, srid=4326),
                        location_name=place, **fields)

    # ── References ───────────────────────────────────────────────────────

    def _seed_references(self, users, communities):
        self.stdout.write("Seeding references…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, sam, ana = users["diego@ecobasa.demo"], users["sam@ecobasa.demo"], users["ana@ecobasa.demo"]
        P, N, X = Reference.IMPRESSION_POSITIVE, Reference.IMPRESSION_NEUTRAL, Reference.IMPRESSION_NEGATIVE
        CONFIRMED, PENDING, DECLINED = (
            ReferenceSkill.STATUS_CONFIRMED, ReferenceSkill.STATUS_PENDING, ReferenceSkill.STATUS_DECLINED,
        )

        # Shared ones show up for staff to pick from; the homepage takes a few of the featured
        specs = [
            # About a person — from the accepted sourdough match: gift name + a skill Ana
            # doesn't list yet, waiting for her to confirm it
            dict(author=mireille, subject=ana, impression=P, age_days=3, share=True, featured=True,
                 text="Her starter argued with mine for an hour, then they made the best loaf of my life.",
                 gift_names=["Sourdough starter (opinionated)"], skills=[("Bread Baking", PENDING)]),
            # About a person — a skill they have (confirmed) and one of their offers by name
            dict(author=diego, subject=bjorn, impression=P, age_days=12, share=True, featured=True,
                 text="Built us a gate the goat can't open. The goat is furious. We are delighted.", photo="goat.jpg",
                 gift_names=["Slightly judgmental goat"], skills=[("Woodworking", CONFIRMED)]),
            # About a community — from the accepted volunteer stay; one tag declined
            dict(author=sam, subject=communities["Three Goats and a Dream Farm"], impression=P, age_days=8,
                 share=True, featured=True,
                 text="Two weeks of mud walls and goat supervision. Came for solar, stayed for the cob.",
                 skills=[("Natural Building", CONFIRMED), ("Yoga", DECLINED)]),
            dict(author=mireille, subject=communities["Sonnenkraut Ecovillage"], impression=N, age_days=20,
                 text="Lovely people. I now own more zucchini than I own furniture."),
            # About a listing
            dict(author=bjorn, subject=Listing.objects.get(title="Zucchini", owner=luna),
                 match=Match.objects.filter(from_user=bjorn, content_type__model="listing", object_id__in=Listing.objects.filter(
                     title="Zucchini", owner=luna).values("pk")).first(),
                 impression=N, age_days=6, share=True,
                 text="Took three kilos. Fourteen more followed me home. I did not ask questions."),
            # About a user skill
            dict(author=luna, subject=Listing.objects.get(owner=diego, type="offer", skill__name="Natural Building"),
                 impression=P, age_days=15, share=True, featured=True,
                 text="Taught me to read a wall by knocking on it. The wall now knocks back. Highly recommended."),
            # About a community skill — the one negative
            dict(author=ana, subject=Listing.objects.get(
                    community=communities["Kombucha Commune"], event=None, type="offer", skill__name="Fermentation"),
                 impression=X, age_days=2,
                 text="The lecture lasted three hours and had an intermission. The SCOBY was lovely though."),
        ]

        for spec in specs:
            self._seed_reference(created_at=timezone.now() - timedelta(days=spec.pop("age_days")), **spec)

    def _seed_reference(self, author, subject, text, created_at, impression=Reference.IMPRESSION_POSITIVE,
                        match=None, share=False, featured=False, photo=None, gift_names=(), skills=(), people=(),
                        place=None, pending=False):
        """A reference written at `created_at`, with its notification then. With a `place`
        (a tour's stop) one of many in a guestbook, `pending` until confirmed."""
        reference, created = Reference.objects.get_or_create(
            author=author,
            content_type=ContentType.objects.get_for_model(subject),
            object_id=str(subject.pk),
            place_type=ContentType.objects.get_for_model(place) if place else None,
            place_id=str(place.pk) if place else "",
            defaults={
                "pending": pending,
                "recipient": subject if isinstance(subject, User) else subject.get_match_owner(),
                "impression": impression,
                "text": text,
                "gift_names": list(gift_names),
                "match": match,
                "share_publicly": share,
            },
        )
        if not created:
            return reference
        Reference.objects.filter(pk=reference.pk).update(
            created_at=created_at, featured_at=created_at if featured else None,
        )
        if photo:
            _seed_image(reference.photo, photo)
            reference.save(update_fields=["photo"])
        for skill_name, status in skills:
            skill, _created = Skill.objects.get_or_create(name=skill_name)
            ReferenceSkill.objects.create(reference=reference, skill=skill, status=status)
        reference.people.set(people)
        notify_reference_created(reference)
        Notification.objects.filter(reference=reference).update(created_at=created_at)
        return reference

    # ── Projects ─────────────────────────────────────────────────────────

    def _seed_projects(self, users, communities):
        """A dated project with needs and stays (confirmed, requested, overlapping so the
        calendar warns), an ongoing one, and a stale one whose ambassador gets asked."""
        from events.forms import skill_for_title
        from events.models import Event

        self.stdout.write("Seeding projects…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        sam, diego = users["sam@ecobasa.demo"], users["diego@ecobasa.demo"]
        sonnenkraut = communities["Sonnenkraut Ecovillage"]
        kombucha = communities["Kombucha Commune"]
        today = timezone.localdate()

        def project(community, title, needs, learn=(), **fields):
            obj, created = Event.objects.get_or_create(
                community=community, title=title, defaults={"created_by": community.ambassador, **fields},
            )
            # What helpers can learn: the community's skills in the project, listed with it
            # while the project runs
            for name in learn:
                Listing.objects.get_or_create(
                    event=obj, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL, skill=get_or_create_skill(name)[0],
                )
            # Needs (the community's wishes in it) are added by title, so re-running adds new
            # demo needs to older demo data
            for order, (kind, need_title, quantity, unit, details) in enumerate(needs):
                skill = None
                if kind in (Listing.KIND_HANDS, Listing.KIND_KNOWLEDGE):
                    skill = skill_for_title(need_title) or Skill.objects.filter(name__iexact=need_title).first()
                need, _need_created = Listing.objects.get_or_create(
                    event=obj, type=Listing.TYPE_WISH, title=need_title, defaults=dict(
                        kind=kind, order=order, quantity=quantity, unit=unit, description=details, skill=skill,
                    ),
                )
                # Tools and materials get their category from what they are
                _as_the_form_would(need)
            return obj, created

        stove, created = project(
            sonnenkraut, "Rocket stove for the community kitchen",
            [
                (Listing.KIND_HANDS, "Natural Building", 2, "people", ""),
                (Listing.KIND_HANDS, "Masonry", 1, "people", ""),
                (Listing.KIND_MATERIAL, "Field stones", 300, "pieces", "fist to head size"),
                (Listing.KIND_MATERIAL, "Clay", 200, "kg", ""),
                (Listing.KIND_MATERIAL, "Chimney pipe", 3, "m", "15 cm diameter"),
                (Listing.KIND_TOOL, "Concrete mixer", None, "", ""),
            ],
            learn=["Natural Building", "Masonry", "Rocket Stove Building"],
            description="Our old kitchen stove eats a forest a winter. We want to build a rocket stove "
                        "with a cob bench next to it, and learn how to build more of them.",
            starts_on=today + timedelta(days=7), ends_on=today + timedelta(days=50),
            food_provided=True, bed_provided=True, volunteers_wanted=4,
            provided_note="Tent spots, the workshop, a ride from Görlitz station",
        )
        project(
            sonnenkraut, "Food forest care",
            [
                (Listing.KIND_HANDS, "Permaculture Design", None, "", ""),
                (Listing.KIND_TOOL, "Scythe", 2, "pieces", ""),
                (Listing.KIND_HANDS, "Woodworking", 1, "people", "a bench under the old apple tree"),
            ],
            learn=["Permaculture Design"],
            description="Mulching, pruning and planting in our young food forest, whenever you are around.",
            food_provided=True,
        )
        stale, _stale_created = project(
            kombucha, "Straw-bale guest house",
            [(Listing.KIND_MATERIAL, "Straw bale", 120, "pieces", ""), (Listing.KIND_KNOWLEDGE, "Natural Building", None, "", "")],
            description="Planning a small guest house for the fermentation workshops.",
            food_provided=True,
        )
        Event.objects.filter(pk=stale.pk).update(updated_at=timezone.now() - timedelta(days=75))

        # Björn (Bautzen, 40 km away) is a woodworker and gives away scythes: the matching
        # suggests the food forest's needs to him, and him to Luna
        self._thing(bjorn, Listing.TYPE_OFFER, Listing.KIND_TOOL, "Scythe", quantity=2,
                    description="Two old ones, sharp enough, with a whetstone.")
        # Wishes for knowledge and helping hands work outside projects too
        Listing.objects.get_or_create(
            owner=sam, type=Listing.TYPE_WISH, kind=Listing.KIND_KNOWLEDGE, title="How to size a battery bank",
            defaults={"description": "Two panels, one fridge, a lot of optimism.", "skill": get_or_create_skill("Solar Panel Installation")[0]},
        )
        Listing.objects.get_or_create(
            owner=diego, type=Listing.TYPE_WISH, kind=Listing.KIND_HANDS, title="Helping hands for the clay harvest",
            defaults={"quantity": 3, "unit": "people", "description": "One weekend in spring, lunch included."},
        )

        if not created:
            return
        needs = {need.title: need for need in stove.needs()}
        stays = [
            # (who, from, to, status, {need: how much})
            (bjorn, 7, 21, Match.STATUS_ACCEPTED, {"Natural Building": 1, "Field stones": 120}),
            (mireille, 10, 17, Match.STATUS_ACCEPTED, {"Clay": 80}),
            (diego, 12, 26, Match.STATUS_PENDING, {"Masonry": 1, "Concrete mixer": None}),
            (sam, 14, 20, Match.STATUS_PENDING, {"Natural Building": 1}),
        ]
        for who, start, end, status, need_titles in stays:
            match = Match(from_user=who, recipient=luna, message="I'd love to help with the rocket stove!", status=status)
            match.target = stove
            match.save()
            StayDetails.objects.create(
                match=match, volunteer_mode="wish",
                stay_from=timezone.now() + timedelta(days=start), stay_to=timezone.now() + timedelta(days=end),
            )
            for title, quantity in need_titles.items():
                Contribution.objects.create(listing=needs[title], match=match, quantity=quantity)
            if status == Match.STATUS_ACCEPTED:
                MatchMessage.objects.create(match=match, sender=luna, body="Welcome!", status_to=status)
                Match.objects.filter(pk=match.pk).update(responded_at=timezone.now())

    # ── Community events ─────────────────────────────────────────────

    def _seed_community_events(self, users, communities):
        """Community events: an open day with hours that people just come to, a weekend
        seminar people ask first for, and a harvest festival over three days that also
        needs helping hands. Guests who said "I'm coming", some with people they bring,
        so the calendar counts them."""
        from events.models import Event

        self.stdout.write("Seeding community events…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, ana, sam = users["diego@ecobasa.demo"], users["ana@ecobasa.demo"], users["sam@ecobasa.demo"]
        today = timezone.localdate()

        def event(community, title, **fields):
            obj, _created = Event.objects.get_or_create(
                community=community, title=title,
                defaults={"created_by": community.ambassador, "kind": Event.KIND_COMMUNITY_EVENT, **fields},
            )
            return obj

        def coming(who, event, people, days=None):
            """Said "I'm coming": accepted at once, nobody answers."""
            match, created = self._get_or_create_match(
                who, event.manager, event, message="", status=Match.STATUS_ACCEPTED, responded_at=timezone.now(),
            )
            if created:
                first, last = days or (event.starts_on, event.ends_on)
                StayDetails.objects.create(
                    match=match, volunteer_mode=StayDetails.MODE_COME, people=people,
                    stay_from=_day_start(first), stay_to=_day_start(last),
                )

        open_day_on = today + timedelta(days=12)
        open_day = event(
            communities["Sonnenkraut Ecovillage"], "Open day: compost toilets and other wonders",
            description="Guided walks every hour from 14:00, soup at 17:00. Bring questions, "
                        "children and sturdy shoes; leave the dog at home, the goats object.",
            starts_on=open_day_on, ends_on=open_day_on,
            starts_at=datetime_time(14, 0), ends_at=datetime_time(18, 0),
            is_open=True, food_provided=True,
        )
        coming(bjorn, open_day, 3)
        coming(sam, open_day, 1)
        coming(diego, open_day, 2)

        seminar_on = today + timedelta(days=26)
        seminar = event(
            communities["Kombucha Commune"], "Fermentation weekend",
            description="Two days of sauerkraut, kefir and kombucha, from the first jar to a cellar "
                        "full. Twelve places; tell us what you already know.",
            starts_on=seminar_on, ends_on=seminar_on + timedelta(days=1),
            is_open=False, food_provided=True, bed_provided=True, volunteers_wanted=12,
            provided_note="Jars and cultures to take home",
        )
        Listing.objects.get_or_create(
            event=seminar, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL,
            skill=get_or_create_skill("Fermentation")[0],
        )
        # People ask first: one asked and waits for Mireille's answer
        match, created = self._get_or_create_match(
            luna, mireille, seminar, message="Could I come with my sourdough questions too?",
        )
        if created:
            StayDetails.objects.create(
                match=match, volunteer_mode="offer",
                stay_from=_day_start(seminar.starts_on), stay_to=_day_start(seminar.ends_on),
            )

        festival_from = today + timedelta(days=40)
        festival = event(
            communities["Three Goats and a Dream Farm"], "Olive harvest festival",
            description="Three days of picking, pressing and eating under the trees. Music in the "
                        "evenings, a tent spot for everyone who helps.",
            starts_on=festival_from, ends_on=festival_from + timedelta(days=2),
            is_open=True, food_provided=True, provided_note="Tent spots under the olive trees",
        )
        Listing.objects.get_or_create(
            event=festival, type=Listing.TYPE_WISH, title="Helping hands",
            defaults=dict(kind=Listing.KIND_HANDS, quantity=6, unit="people", description="for the picking"),
        )
        coming(ana, festival, 2)
        coming(mireille, festival, 1, days=(festival.starts_on + timedelta(days=1), festival.ends_on))

    # ── Gift-circles ─────────────────────────────────────────────────────

    def _seed_gift_circles(self, users, communities):
        """Gift-circles: one last week by the river in Görlitz, its Giftsheet closed (a wish
        fulfilled, a ladder to lend, an open wish with an idea, a guest and a walk-in known
        only by name); the next one at Luna's home with what people bring and a scribe; and
        one online, in Mireille's timezone."""
        from events import kinds
        from events.models import Event
        from gift_economy.gift_circles.giftsheet import entries, settle
        from gift_economy.gift_circles.models import Attendee, Brought, Entry, Giftsheet, Guest, Idea, Scribe

        self.stdout.write("Seeding gift-circles…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        sam, jules, freja = users["sam@ecobasa.demo"], users["jules@ecobasa.demo"], users["freja@ecobasa.demo"]
        today = timezone.localdate()

        def circle(title, host, **fields):
            obj, _created = Event.objects.get_or_create(
                kind=kinds.GIFT_CIRCLE, title=title,
                defaults={"created_by": host, "host_user": host, "is_open": True, **fields},
            )
            return obj

        def coming(who, event, keep=True):
            """Said "I'm coming", and whether their lines stay on ecobasa."""
            match, created = self._get_or_create_match(
                who, event.manager, event, message="", status=Match.STATUS_ACCEPTED, responded_at=timezone.now(),
            )
            if created:
                StayDetails.objects.create(
                    match=match, volunteer_mode=StayDetails.MODE_COME, people=1,
                    stay_from=_day_start(event.starts_on), stay_to=_day_start(event.starts_on),
                )
            Attendee.objects.get_or_create(event=event, user=who, defaults={"keep_on_ecobasa": keep})

        goerlitz = Point(14.9905, 51.1555, srid=4326)
        last_on = today - timedelta(days=6)
        last = circle(
            "Gift-circle by the river", luna,
            description="Bring a blanket, a wish and something you could give. We sit under the "
                        "big lime tree; if it rains, in the boathouse next to it.",
            starts_on=last_on, ends_on=last_on, starts_at=datetime_time(17, 0), ends_at=datetime_time(18, 30),
            location_name="Riverside meadow, Görlitz", location=goerlitz, country="DE",
            potluck_note="Something to share for the picnic afterwards",
        )
        Attendee.objects.get_or_create(event=last, user=luna, defaults={"keep_on_ecobasa": True})
        coming(bjorn, last)
        coming(sam, last, keep=False)
        tilda, _created = Guest.objects.get_or_create(
            event=last, email="tilda@guest.demo",
            defaults=dict(name="Tilda", confirmed_at=timezone.now() - timedelta(days=9), share_email=True),
        )
        Scribe.objects.get_or_create(event=last, user=sam)
        sheet, created = Giftsheet.objects.get_or_create(event=last)
        if created:
            def line(type, text, state=Entry.STATE_OPEN, **fields):
                return Entry.objects.create(event=last, type=type, text=text, state=state, created_by=sam, **fields)

            line(Entry.TYPE_WISH, "Help carrying a sofa up to the third floor", Entry.STATE_FULFILLED,
                 from_user=bjorn, for_user=sam)
            line(Entry.TYPE_OFFER, "A long ladder", Entry.STATE_FULFILLED, from_user=luna, for_user=bjorn, lend=True)
            spanish = line(Entry.TYPE_WISH, "Someone to practise Spanish with", from_guest=tilda)
            Idea.objects.create(entry=spanish, text="The language café in the library, Thursdays",
                                from_user=luna, created_by=sam)
            line(Entry.TYPE_OFFER, "Sourdough starter, as much as you like", Entry.STATE_FULFILLED,
                 from_name="Konrad", for_guest=tilda)
            trailer = line(Entry.TYPE_WISH, "A bike trailer for a weekend", from_user=sam)
            Idea.objects.create(entry=trailer, text="Ask the bike workshop at the station",
                                from_name="Konrad", created_by=sam)
            sheet.closed_at = sheet.results_sent_at = timezone.now() - timedelta(days=6)
            sheet.closed_by = luna
            sheet.save()
            settle(last, entries(last).filter(match=None))

        # How it went: stories by who came, about the gift-circle, its host, a lent offer
        # from its Giftsheet and an idea; all but the one about the circle placed at it
        def story(author, subject, text, age_days, place=last, **fields):
            if subject is not None:
                self._seed_reference(
                    author, subject, text, timezone.now() - timedelta(days=age_days), place=place, **fields,
                )

        story(bjorn, last, "Twelve of us under the lime tree, and by the end everyone had said a wish out loud. "
                           "Sam and I carried a sofa up three floors the next day; it still feels like a party.",
              5, place=None, share=True)
        story(sam, luna, "Luna kept the rounds going so calmly that even the shy ones spoke. And she remembered "
                         "everyone's name for the Giftsheet without asking twice.", 5)
        ladder = Entry.objects.filter(event=last, text="A long ladder").exclude(listing=None).first()
        story(bjorn, ladder.listing if ladder else None,
              "Borrowed the ladder the day after and finally cleaned the gutters. Back on Sunday, with a jar of honey.", 4)
        idea = Idea.objects.filter(entry__event=last, text__startswith="The language café").first()
        story(sam, idea, "Tilda went on Thursday and now practises Spanish there every week. Small idea, big difference.", 3)

        next_on = today + timedelta(days=22)
        upcoming = circle(
            "Gift-circle in Luna's living room", luna,
            description="The second one: thanks for last time's gifts, and new wishes. Room for "
                        "twelve on the sofas and the floor.",
            starts_on=next_on, ends_on=next_on, starts_at=datetime_time(19, 0), ends_at=datetime_time(20, 30),
            location_name="Görlitz", location=Point(14.9857, 51.1642, srid=4326), country="DE",
            max_people=12, potluck_note="Soup is on us, bring bread or something sweet",
            previous=last,
        )
        coming(bjorn, upcoming)
        coming(sam, upcoming)
        Scribe.objects.get_or_create(event=upcoming, user=bjorn)
        for person in (luna, bjorn):
            listing = Listing.objects.current().filter(owner=person, community=None, tour=None).first()
            if listing is not None:
                Brought.objects.get_or_create(event=upcoming, listing=listing)

        online_on = today + timedelta(days=9)
        online = circle(
            "Gift-circle online: skills to share", mireille,
            description="A video call for everyone who'd like to try a gift-circle from home. "
                        "Wishes for help that works at a distance are especially welcome.",
            starts_on=online_on, ends_on=online_on, starts_at=datetime_time(18, 0), ends_at=datetime_time(19, 30),
            is_online=True, timezone="Europe/Paris", languages=["en", "fr"], max_people=12,
        )
        coming(jules, online)
        coming(freja, online)

        # Hosted by a community, at its place: its members invited, who lives nearby
        # suggested (as the form's "Invite our members" and "Invite people nearby")
        from gift_economy.gift_circles.invitations import invite, suggest_nearby
        from gift_economy.matches.models import Suggestion

        sonnenkraut = communities["Sonnenkraut Ecovillage"]
        at_home_on = today + timedelta(days=12)
        at_home, created = Event.objects.get_or_create(
            kind=kinds.GIFT_CIRCLE, title="Gift-circle in the Sonnenkraut barn", community=sonnenkraut,
            defaults={
                "created_by": luna, "is_open": True, "starts_on": at_home_on, "ends_on": at_home_on,
                "starts_at": datetime_time(16, 0), "ends_at": datetime_time(17, 30),
                "description": "For the village and the neighbours: what we wish for this winter, and "
                               "what we can give. Tea from the herb garden.",
            },
        )
        if created:
            invite(at_home, luna, [person for person in sonnenkraut.members() if person != luna], [], "")
        if not Suggestion.objects.filter(reason=Suggestion.REASON_NEAR_GIFT_CIRCLE, other_id=str(at_home.pk)).exists():
            suggest_nearby(at_home, luna)

    # ── Skill-sharing from afar ──────────────────────────────────────────

    def _seed_skill_sharing(self, users):
        """Skills and knowledge shared from afar, matched however far apart: Valeria in
        Costa Rica offers Spanish to Sam in Utrecht (Sam can start an online skill-sharing
        from the suggestion), Luna gives advice on food forests to Nils in Panama, and
        Mireille's online skill-sharing on fermentation invites Björn and is suggested to
        Freja in Copenhagen, who wishes to learn it from afar too."""
        from events import kinds
        from events.models import Event
        from gift_economy.gift_circles.bringing import bring
        from gift_economy.gift_circles.invitations import invite

        self.stdout.write("Seeding skill-sharing from afar…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        sam, valeria, nils = users["sam@ecobasa.demo"], users["valeria@ecobasa.demo"], users["nils@ecobasa.demo"]
        freja = users["freja@ecobasa.demo"]
        spanish = get_or_create_skill("Spanish")[0]
        permaculture = get_or_create_skill("Permaculture Design")[0]
        fermentation = get_or_create_skill("Fermentation")[0]

        def from_afar(owner, type, skill, kind=Listing.KIND_SKILL, **fields):
            listing, _created = Listing.objects.get_or_create(
                owner=owner, community=None, event=None, tour=None, type=type, kind=kind, skill=skill, defaults=fields,
            )
            if not listing.from_afar:
                # Saved, so the matching finds what fits it from afar
                listing.from_afar = True
                listing.save()
            return listing

        from_afar(valeria, Listing.TYPE_OFFER, spanish, level=Listing.LEVEL_EXPERT,
                  description="Native speaker. Happy to chat over video while the howler monkeys provide ambience.")
        from_afar(sam, Listing.TYPE_WISH, spanish, level=Listing.LEVEL_BEGINNER,
                  description="Enough to order coffee and apologise for my accent.")
        from_afar(luna, Listing.TYPE_OFFER, permaculture, kind=Listing.KIND_KNOWLEDGE,
                  title="Planning a food forest", description="Send me a sketch of your land and we'll go through it on a call.")
        from_afar(nils, Listing.TYPE_WISH, permaculture, kind=Listing.KIND_KNOWLEDGE,
                  title="Which trees for a tropical food forest?", description="Half an acre, lots of rain, very curious neighbours.")
        offer = from_afar(mireille, Listing.TYPE_OFFER, fermentation)
        from_afar(bjorn, Listing.TYPE_WISH, fermentation)

        day = timezone.localdate() + timedelta(days=12)
        circle, created = Event.objects.get_or_create(
            kind=kinds.GIFT_CIRCLE, title="Online skill-sharing: Fermentation",
            defaults=dict(
                created_by=mireille, host_user=mireille, is_open=True, is_online=True,
                description="Sauerkraut, kombucha and whatever is bubbling in your kitchen: we share "
                            "what we know over a video call. Bring your questions and your jars.",
                starts_on=day, ends_on=day, starts_at=datetime_time(18, 0), ends_at=datetime_time(19, 0),
                timezone="Europe/Paris", languages=["en", "fr"], max_people=12,
            ),
        )
        if created:
            invite(circle, mireille, [bjorn], [], "")
            bring(circle, offer)
        # Freja wishes to learn it from afar too: she hears about the circle
        from_afar(freja, Listing.TYPE_WISH, fermentation, level=Listing.LEVEL_BEGINNER,
                  description="My kombucha tastes like vinegar and regret.")

    # ── Community-Tours ──────────────────────────────────────────────────

    def _seed_tours(self, users, communities):
        """Tours from event to event and community to community: a van that looks for
        travellers, a bike ride to a building project, a tour idea with stops but no
        dates, two ideas without stops (on the map about where their organisers live),
        a personal tour that is in no list, and two rides (a car, a train)."""
        from events.models import Event
        from tours.models import Stop, Tour, append_stop

        self.stdout.write("Seeding community tours…")
        luna, bjorn, mireille = users["luna@ecobasa.demo"], users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, ana, sam = users["diego@ecobasa.demo"], users["ana@ecobasa.demo"], users["sam@ecobasa.demo"]
        sonnenkraut, kombucha = communities["Sonnenkraut Ecovillage"], communities["Kombucha Commune"]
        goats, barefoot = communities["Three Goats and a Dream Farm"], communities["Barefoot Bureaucracy House Project"]
        today = timezone.localdate()

        def day(n):
            return today + timedelta(days=n)

        def place(name, lon, lat, country):
            return {"name": name, "location": Point(lon, lat, srid=4326), "country": country}

        def tour(title, organiser, stops=(), learn=(), image=None, **fields):
            obj, created = Tour.objects.get_or_create(
                title=title, defaults={"organiser": organiser, "published_at": timezone.now(), **fields},
            )
            if not created:
                obj.rebuild_route()  # also on older demo data
                return obj
            for name in learn:
                obj.learn_skills.add(get_or_create_skill(name)[0])
            for stop in stops:
                append_stop(Stop(tour=obj, **stop))
            if image:
                _seed_image(obj.image, image)
                obj.save(update_fields=["image"])
            return obj

        open_day = Event.objects.get(community=sonnenkraut, title__startswith="Open day")
        seminar = Event.objects.get(community=kombucha, title="Fermentation weekend")
        festival = Event.objects.get(community=goats, title="Olive harvest festival")
        stove = Event.objects.get(community=sonnenkraut, title="Rocket stove for the community kitchen")

        jars = tour(
            "Jars, olives and a long way south", luna,
            stops=[
                dict(event=open_day, arrive_on=open_day.starts_on, leave_on=open_day.starts_on + timedelta(days=1),
                     note="We leave the morning after the open day."),
                dict(community=barefoot, arrive_on=day(15), leave_on=day(17), flexible=True,
                     note="Two nights, if their couch still exists."),
                dict(event=seminar, arrive_on=seminar.starts_on - timedelta(days=1), leave_on=seminar.ends_on + timedelta(days=1)),
                dict(event=festival, arrive_on=festival.starts_on, leave_on=festival.ends_on, onward_mode="train"),
            ],
            learn=["Fermentation", "Natural Building"],
            image="kombucha.jpg",
            description="From the compost toilets of Görlitz to the olive trees of Extremadura, with a "
                        "fermentation weekend in the Pyrenees on the way. Three seats in the van are free.",
            travel_mode="van", open_to_join=True, max_people=3, children_welcome=True,
            costs_note="We share diesel and tolls by kilometre; nobody pays for an empty seat.",
            good_to_know="The van has a fridge for the cultures and no room for big suitcases.",
        )
        bikes = tour(
            "By bike to the rocket stove", sam,
            stops=[
                dict(community=barefoot, arrive_on=day(2), leave_on=day(3)),
                dict(place("Campsite on the Fulda, Kassel", 9.4797, 51.3127, "DE"), arrive_on=day(6), leave_on=day(7), flexible=True),
                dict(place("Old mill hostel, Leipzig", 12.3731, 51.3397, "DE"), arrive_on=day(9), leave_on=day(10), flexible=True),
                dict(event=stove, arrive_on=day(12), leave_on=day(22)),
            ],
            learn=["Natural Building", "Rocket Stove Building"],
            image="cob_hut.jpg",
            description="Utrecht to Görlitz on two wheels, to help build the rocket stove and cob bench "
                        "at Sonnenkraut. About 80 km a day, slower uphill.",
            travel_mode="bicycle", open_to_join=True, max_people=2, animals_welcome=True,
            good_to_know="Bring your own tent and a spare inner tube.",
        )
        tour(
            "Hitchhiking the Pyrenees, someday", diego,
            stops=[dict(community=goats), dict(community=kombucha), dict(place("Mountain refuge, Andorra", 1.5218, 42.5063, "AD"))],
            learn=["Fermentation", "Herbal Medicine"],
            description="No dates yet: from our farm up to the Kombucha Commune and over the mountains, "
                        "whenever the olives let us go.",
            travel_mode="hitchhiking", open_to_join=True, max_people=1,
        )
        seeds = tour(
            "Seed swap tour through Portugal", ana,
            learn=["Beekeeping", "Herbal Medicine"],
            description="An idea: a summer from farm to farm with a box of seeds, swapping what grows "
                        "well in dry soil. Tell me where we should stop.",
            travel_mode="car", open_to_join=True, max_people=2, children_welcome=True, animals_welcome=True,
            countries=["PT", "ES"],
        )
        tour(
            "Woodworking by train to the north", bjorn,
            learn=["Woodworking", "Beekeeping"],
            description="An idea: by train from community to community up to Scandinavia, carving spoons "
                        "and learning how others build their houses.",
            travel_mode="train", open_to_join=True, countries=["DK", "SE", "NO"],
        )
        tour(
            "Visiting the Kombucha Commune", mireille,
            stops=[dict(place("Lyon", 4.8357, 45.764, "FR"), arrive_on=day(30), leave_on=day(32)),
                   dict(community=kombucha, arrive_on=day(33), leave_on=day(40))],
            description="Back home via my sister's.",
            travel_mode="train", open_to_join=False, listed=False,
        )

        # Who joins the van: Sam from the second stop on (accepted), Diego asks for the
        # last part only (open)
        self._seed_join(jars, sam, 1, 3, "accepted", "I can help with the jars, and I'd love to see the olives.")
        self._seed_join(jars, diego, 2, 3, "pending", "Could you take me from the fermentation weekend down south?")
        # Tour visits: the house project agreed, the fermentation weekend is asked
        self._seed_visit(jars, 1, "accepted", "We are a small group with a van full of jars. We'd cook for everyone one evening.")
        self._seed_visit(jars, 2, "pending", "We'd love to join the weekend as a group and help with setting up.")

        # Vehicles and what the tours still look for (gifts.Listing.tour)
        from tours.models import Vehicle
        van, created = Vehicle.objects.get_or_create(tour=jars, label="Luna's van", defaults={
            "seats": 2, "sleeps": 2, "note": "A fridge for the cultures, a roof box; three on the front bench, a bed for two in the back", "others_may_drive": True,
        })
        if created:
            van.drivers.add(luna, sam)
        self._seed_tour_need(jars, "Someone to share the driving", Listing.KIND_HANDS, quantity=1, unit="people")
        self._seed_tour_need(bikes, "Carpentry", Listing.KIND_HANDS, skill="Carpentry", quantity=2, unit="people",
                             description="For the cob bench around the stove")
        self._seed_tour_need(seeds, "Van", Listing.KIND_VEHICLE, description="Or a car with a big boot")

        # Rides: from one place to another on one day, like the ride form makes them
        hamburg = tour(
            "Hamburg → Copenhagen", bjorn,
            stops=[dict(place("Hamburg", 9.9937, 53.5511, "DE"), leave_on=day(5), leave_at=datetime_time(8, 30)),
                   dict(place("Copenhagen", 12.5683, 55.6761, "DK"), arrive_on=day(5))],
            description="Up north to the woodworking week, back the Sunday after. Happy to stop for a swim on the way.",
            travel_mode="car", open_to_join=True,
        )
        car, created = Vehicle.objects.get_or_create(tour=hamburg, label="Car", defaults={
            "seats": 3, "note": "Room for a backpack each, the tools ride in the boot",
        })
        if created:
            car.drivers.add(bjorn)
        tour(
            "Lyon → Montpellier", mireille,
            stops=[dict(place("Lyon", 4.8357, 45.764, "FR"), leave_on=day(9), leave_at=datetime_time(10, 0)),
                   dict(place("Montpellier", 3.8767, 43.6108, "FR"), arrive_on=day(9))],
            description="Taking the train south with a basket of kombucha starters. Company welcome.",
            travel_mode="train", open_to_join=True, max_people=3,
            good_to_know="Bring your own lunch, I bring the tea.",
        )
        self._seed_boat_tour(users, communities, tour, place, day)
        self._seed_gifts_along_tours(users, communities)

    def _seed_gift_circles_on_tours(self, users, communities):
        """Gift-circles the tours organise, each answered apart from the stay:
        - Jars tour at the house project: proposed with the visit, both agreed, organised
          (the host was told in the conversation)
        - Jars tour at the fermentation weekend: proposed with the visit, both unanswered
        - Bike tour at the rocket stove: the stay declined, the gift-circle agreed (the
          tour comes only for it), not organised yet
        - Bike tour at the old mill hostel: another place, the gift-circle is its event
        - The boat tour at the cacao farm: proposed later, declined, the stay agreed"""
        from django.urls import reverse
        from events import kinds
        from events.models import Event
        from tours.models import Stop, Tour
        from tours.visits import answer_gift_circle, propose_gift_circle, tell_host_of_gift_circle

        self.stdout.write("Seeding gift-circles on tours…")
        site = settings.SITE_URL.rstrip("/")

        def organise(stop, title, **fields):
            """What "Organise a gift-circle here" does, once the host agreed."""
            if stop.gift_circle_id or (stop.event_id and stop.event.host_tour_id):
                return
            day = stop.arrive_on or stop.leave_on
            place = stop.gift_circle_place()
            event = Event.objects.create(
                kind=kinds.GIFT_CIRCLE, host_tour=stop.tour, title=title, created_by=stop.tour.organiser,
                starts_on=day, ends_on=day, is_open=True, location=place.location, country=place.country,
                location_name=stop.name if place is stop else place.location_name, **fields,
            )
            if stop.community_id:
                stop.gift_circle = event
                stop.save(update_fields=["gift_circle"])
                tell_host_of_gift_circle(
                    stop, stop.tour.organiser, site + event.get_absolute_url(), site + reverse("help:gift_circles") + "#what",
                )
            else:
                stop.event = event
                stop.save(update_fields=["event"])

        def proposed(stop):
            if not stop.gift_circle_answer:
                stop.gift_circle_answer = Stop.GIFT_CIRCLE_PROPOSED
                stop.save(update_fields=["gift_circle_answer"])

        def answered(stop, agreed):
            if stop.gift_circle_answer == Stop.GIFT_CIRCLE_PROPOSED:
                answer_gift_circle(stop, agreed)

        jars = Tour.objects.get(title="Jars, olives and a long way south")
        barefoot = jars.stops.get(community__name="Barefoot Bureaucracy House Project", event=None)
        seminar = jars.stops.get(event__title="Fermentation weekend")
        proposed(barefoot)
        answered(barefoot, agreed=True)
        organise(
            barefoot, "Gift-circle at the house project", starts_at=datetime_time(18, 0), ends_at=datetime_time(19, 30),
            description="The van crew and the house project in one circle on the courtyard: what we "
                        "wish for, what we can give. Jars of kimchi for everyone.",
        )
        proposed(seminar)

        bikes = Tour.objects.get(title="By bike to the rocket stove")
        mill = bikes.stops.get(name__startswith="Old mill hostel")
        stove = bikes.stops.get(event__title="Rocket stove for the community kitchen")
        self._seed_visit(bikes, list(bikes.ordered_stops()).index(stove), Match.STATUS_DECLINED,
                         "Two of us on bikes, happy to help with the stove and the bench.")
        stove.refresh_from_db()
        proposed(stove)
        answered(stove, agreed=True)
        organise(
            mill, "Gift-circle at the old mill", starts_at=datetime_time(19, 0), ends_at=datetime_time(20, 30),
            description="On our way through Leipzig: a circle in the hostel's garden, for the guests and the neighbours.",
        )

        atlantic = Tour.objects.filter(title="Across the Atlantic by sail").first()
        if atlantic is not None:
            farm = atlantic.stops.get(community__name="Cacao Tierra Viva")
            if farm.can_propose_gift_circle:
                propose_gift_circle(farm)
            answered(farm, agreed=False)

    def _seed_gifts_along_tours(self, users, communities):
        """Something for each tour with stops to take along: offered at or near one place on
        its route and wished for at or near a later one (tours.deliveries)."""
        bjorn, mireille = users["bjorn@ecobasa.demo"], users["mireille@ecobasa.demo"]
        diego, ana = users["diego@ecobasa.demo"], users["ana@ecobasa.demo"]
        freja, jules = users["freja@ecobasa.demo"], users["jules@ecobasa.demo"]
        sonnenkraut, kombucha = communities["Sonnenkraut Ecovillage"], communities["Kombucha Commune"]
        goats, barefoot = communities["Three Goats and a Dream Farm"], communities["Barefoot Bureaucracy House Project"]
        cacao = communities["Cacao Tierra Viva"]
        OFFER, WISH = Listing.TYPE_OFFER, Listing.TYPE_WISH
        for holder, type, kind, title, fields in [
            # Jars, olives and a long way south: honey from the open day to the
            # fermentation weekend, a wheelbarrow from the house project to the farm
            (sonnenkraut, OFFER, Listing.KIND_FOOD, "Honey", dict(quantity=6, unit="pieces", description="Six jars of linden honey from our bees.")),
            (kombucha, WISH, Listing.KIND_FOOD, "Honey", dict(quantity=3, unit="pieces", description="To sweeten the next batch of mead.")),
            (barefoot, OFFER, Listing.KIND_TOOL, "Wheelbarrow", dict(description="Sturdy, with a new tyre. We pave our yard now.")),
            (goats, WISH, Listing.KIND_TOOL, "Wheelbarrow", dict(description="Ours lost its wheel and its will to live.")),
            # By bike to the rocket stove: tomato seeds, light enough for a bike, for
            # Sonnenkraut and for Björn, who lives by the route
            (barefoot, OFFER, Listing.KIND_SEEDS_PLANTS, "Tomato", dict(quantity=6, unit="packets", plant_form=Listing.PLANT_FORM_SEEDS,
                                                                       open_pollinated=True, description="Saved from our balcony tomatoes.")),
            (sonnenkraut, WISH, Listing.KIND_SEEDS_PLANTS, "Tomato", dict(quantity=2, unit="packets", plant_form=Listing.PLANT_FORM_SEEDS)),
            (bjorn, WISH, Listing.KIND_SEEDS_PLANTS, "Tomato", dict(quantity=1, unit="packets", plant_form=Listing.PLANT_FORM_SEEDS)),
            # Hitchhiking the Pyrenees: olive oil from the farm up to the commune
            (goats, OFFER, Listing.KIND_FOOD, "Olive oil", dict(quantity=10, unit="l", description="Last season's, pressed down the road.")),
            (kombucha, WISH, Listing.KIND_FOOD, "Olive oil", dict(quantity=5, unit="l")),
            # Visiting the Kombucha Commune: chestnuts found by the way, in the Cévennes
            (diego, OFFER, Listing.KIND_FOOD, "Chestnuts", dict(
                public_good=True, location=Point(3.2200, 44.3600, srid=4326), location_public=True,
                location_name="Chestnut grove by the old road, Lozère",
                description="Old trees by the road, nobody picks them. Bring a bag in October.")),
            (kombucha, WISH, Listing.KIND_FOOD, "Chestnuts", dict(description="For chestnut flour and a winter of pancakes.")),
            # The rides: Björn's goat wool to Freja in Copenhagen, Mireille's kombucha
            # culture to Jules in Montpellier
            (bjorn, OFFER, Listing.KIND_MATERIAL, "Wool", dict(quantity=3, unit="kg", description="Raw, from the goats. They didn't ask, they never do.")),
            (freja, WISH, Listing.KIND_MATERIAL, "Wool", dict(quantity=2, unit="kg", description="Unwashed is fine, I like the smell.")),
            (mireille, OFFER, Listing.KIND_FOOD, "Kombucha", dict(description="A SCOBY with a good temper, and a litre of starter tea.")),
            (jules, WISH, Listing.KIND_FOOD, "Kombucha", dict()),
            # Across the Atlantic: coffee from the cacao farm to Ana as well
            (cacao, OFFER, Listing.KIND_FOOD, "Coffee", dict(quantity=5, unit="kg", description="Shade-grown beside the cacao, sun-dried.")),
            (ana, WISH, Listing.KIND_FOOD, "Coffee", dict(quantity=2, unit="kg", description="For the long evenings of planning our village.")),
        ]:
            self._thing(holder, type, kind, title, **fields)

    def _seed_boat_tour(self, users, communities, tour, place, day):
        """Across the Atlantic by sail, a tour that is over, the way boat hitchhikers go:
        Jules organises it from France, Nils lends Albatroz in Lisbon and sails the first
        leg, Freja comes aboard as skipper in the Azores, Sam joins in Las Palmas while
        they wait for the trade winds, and after Christmas in Grenada the crew stays a
        month at Cacao Tierra Viva for the harvest (and its yoga). In spring they sail
        home by the Azores with the cocoa beans, and make chocolate with Ana in Évora.
        Each step has its day and hour, and the references written afterwards tell the
        story at the stops (tours.timeline)."""
        from gift_economy.matches.models import Contribution, Loan, Match, loan_span
        from tours import deliveries
        from tours.models import Delivery, Tour, vehicle_from_match
        from tours.visits import ask_host

        valeria, ana, nils = users["valeria@ecobasa.demo"], users["ana@ecobasa.demo"], users["nils@ecobasa.demo"]
        freja, jules = users["freja@ecobasa.demo"], users["jules@ecobasa.demo"]
        diego, sam = users["diego@ecobasa.demo"], users["sam@ecobasa.demo"]
        cacao = communities["Cacao Tierra Viva"]
        title = "Across the Atlantic by sail"
        P, CONFIRMED = Reference.IMPRESSION_POSITIVE, ReferenceSkill.STATUS_CONFIRMED

        def at(n, hour, minute):
            return timezone.make_aware(datetime.combine(day(n), datetime_time(hour, minute)))

        # Older demo data had Valeria organise it, the other way round
        old = Tour.objects.filter(title=title).exclude(organiser=jules).first()
        if old is not None:
            self._remove_tour(old)

        # Across in the trade winds from the Canaries in November, back by the Azores in May
        days = [(-417, -411), (-403, -398), (-391, -356), (-336, -328), (-250, -219), (-189, -183), (-175, -173), (-172, -165)]
        lisbon = ("Doca de Alcântara, Lisbon", -9.1724, 38.7030, "PT")
        horta = ("Horta marina, Faial (Azores)", -28.6274, 38.5312, "PT")
        atlantic = tour(
            title, jules,
            stops=[
                dict(place(*lisbon), flexible=True, note="Nils hands Albatroz over and sails the first leg with us."),
                dict(place(*horta), flexible=True, note="Freja comes aboard. We paint Albatroz on the harbour wall, like every crew does."),
                dict(place("Las Palmas marina, Gran Canaria", -15.4183, 28.1300, "ES"), flexible=True,
                     note="Waiting for the trade winds: provisioning, boat work, and finding a fourth for the crossing."),
                dict(place("St. George's, Grenada", -61.7517, 12.0560, "GD"), flexible=True,
                     note="Landfall after the crossing. Christmas in the islands, then slowly west."),
                dict(community=cacao, note="A month of cacao harvest at the farm."),
                dict(place(*horta), flexible=True, note="Freja goes home. Is our painting still there?"),
                dict(place(*lisbon), flexible=True, onward_mode="train", note="Albatroz goes back to Nils."),
                dict(place("Évora", -7.9097, 38.5714, "PT"), note="Roasting, grinding, tasting: chocolate at Ana's."),
            ],
            learn=["Sailing", "Yoga"],
            image="albatroz_at_sea.jpg",
            description="From Lisbon to a cacao farm in Talamanca and back under sail: down to the Canaries for the "
                        "trade winds in November, across to Grenada for Christmas, a month of cacao harvest in Costa "
                        "Rica, and home in spring by the Azores, with the beans for Ana's first chocolate.",
            travel_mode="boat", open_to_join=True, max_people=4,
            costs_note="Everyone pays their own food; harbour fees and diesel we share. Nobody pays for the wind.",
            good_to_know="About three weeks at sea each way, and more than half the time in harbours doing boat work. "
                         "Bring a head torch, seasickness tablets and something to play.",
        )
        for stop, (arrive, leave) in zip(atlantic.ordered_stops(), days):
            if stop.arrive_on != day(arrive) or stop.leave_on != day(leave):
                stop.arrive_on, stop.leave_on = day(arrive), day(leave)
                stop.save(update_fields=["arrive_on", "leave_on"])
        atlantic.rebuild_route()
        Tour.objects.filter(pk=atlantic.pk).update(published_at=at(-517, 21, 14))
        stops = atlantic.ordered_stops()

        # What the people bring: Freja skippers, the farm teaches yoga, Ana makes chocolate
        Listing.objects.get_or_create(
            owner=freja, community=None, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL,
            skill=get_or_create_skill("Sailing")[0],
            defaults={"level": Listing.LEVEL_EXPERT, "description": "Twenty years of night watches. I knit through the dull ones."},
        )
        yoga, _created = Listing.objects.get_or_create(
            community=cacao, event=None, type=Listing.TYPE_OFFER, kind=Listing.KIND_SKILL,
            skill=get_or_create_skill("Yoga")[0],
            defaults={"description": "On the beach below the farm after the morning harvest, the sea counting the breaths."},
        )
        chocolate, _created = self._thing(ana, Listing.TYPE_OFFER, Listing.KIND_FOOD, "Chocolate",
                                          description="Bean-to-bar, stone-ground in our (future) village kitchen.")

        # The boat: Nils lends Albatroz in Lisbon, sails the first leg and gets her back there
        self._seed_tour_need(atlantic, "Sailing boat", Listing.KIND_VEHICLE, lend=True,
                             description="A boat for four that can cross the Atlantic and back, from Portugal")
        boat, _created = self._thing(nils, Listing.TYPE_OFFER, Listing.KIND_VEHICLE, "Sailing boat", lend=True,
                                     description="'Albatroz', a 12 m ketch with a new mainsail, ready for an ocean crossing.")
        _seed_image(boat.image, "albatroz_at_sea.jpg")
        boat.save()
        need = Listing.objects.get(tour=atlantic, type=Listing.TYPE_WISH, title="Sailing boat")
        lend = Match.objects.filter(contributions__listing=need, from_user=nils).first()
        if lend is None:
            lend = Match(
                from_user=nils, recipient=jules, status=Match.STATUS_ACCEPTED,
                message="Albatroz spends the summer in Lisbon. Take her across, she knows the way better than I "
                        "do. I'll sail the first leg with you and fetch her when you're back.",
            )
            lend.target = need
            lend.save()
            Contribution.objects.bulk_create([Contribution(match=lend, listing=need), Contribution(match=lend, listing=boat)])
        starts_at, ends_at = loan_span(day(-417), day(-173))
        Loan.objects.update_or_create(match=lend, defaults={"starts_at": starts_at, "ends_at": ends_at})
        Match.objects.filter(pk=lend.pk).update(created_at=at(-505, 23, 51), responded_at=at(-504, 7, 42))
        # The tour's vehicle comes with the match; Freja and Nils may sail her too
        vehicle = vehicle_from_match(lend)
        vehicle.label, vehicle.sleeps = "Albatroz", 6
        vehicle.note = "12 m ketch: two masts, six berths, a galley that stays level in a gale"
        vehicle.save()
        vehicle.drivers.add(jules, freja, nils)

        # The crew: Diego all the way, Nils to the Azores, Freja from the Azores and back
        # there, Sam from Las Palmas
        for person, start, end, asked, accepted, message in [
            (diego, 0, 7, at(-497, 19, 3), at(-496, 8, 15),
             "I sing badly and fix pumps well. The goats can spare me for nine months."),
            (nils, 0, 1, at(-503, 10, 20), at(-503, 10, 41),
             "As promised: the first leg, to see her into good hands."),
            (freja, 1, 5, at(-470, 6, 58), at(-468, 9, 30),
             "Twenty years of sailing, skipper's licence, working the season at the boatyard in Horta. Count me in."),
            (sam, 2, 7, at(-385, 23, 12), at(-384, 10, 5),
             "We just met at the marina bar. Electrics, cooking, cheerful. Never been seasick (never been at sea)."),
        ]:
            self._seed_join(atlantic, person, start, end, Match.STATUS_ACCEPTED, message)
            Match.objects.filter(traveller__tour=atlantic, traveller__user=person).update(created_at=asked, responded_at=accepted)

        # The farm takes the group for a month, with its yoga
        farm = stops[4]
        if farm.visit_match_id is None:
            ask_host(farm, jules, stay_from=farm.arrive_on, stay_to=farm.leave_on, contributions=[(yoga, None)],
                     message="We're four sailors coming across with Albatroz. Could we help with the harvest for a "
                             "month? And we'd love to join your yoga.")
            farm.refresh_from_db()
            visit = farm.visit_match
            visit.status, visit.responded_at = Match.STATUS_ACCEPTED, timezone.now()
            visit.save()
        Match.objects.filter(pk=farm.visit_match_id).update(created_at=at(-360, 14, 26), responded_at=at(-358, 5, 50))
        visit = Match.objects.get(pk=farm.visit_match_id)

        # The cocoa beans travel along to Ana, and chocolate comes back
        beans, _created = self._thing(cacao, Listing.TYPE_OFFER, Listing.KIND_FOOD, "Cocoa beans", quantity=30, unit="kg",
                                      description="Fermented and sun-dried on our deck, this season's harvest.")
        wish, _created = self._thing(ana, Listing.TYPE_WISH, Listing.KIND_FOOD, "Cocoa beans", quantity=10, unit="kg",
                                     description="For a first try at bean-to-bar chocolate in our (future) village kitchen.")
        delivery = Delivery.objects.filter(tour=atlantic, offer=beans).first()
        if delivery is None:
            pair = next((p for p in deliveries.delivery_suggestions(atlantic) if p.offer == beans), None)
            if pair is not None:
                delivery = deliveries.take(
                    atlantic, pair, jules,
                    to_giver="Valeria, could we take 10 kg of your beans home for Ana's chocolate?",
                    to_receiver="Hola Ana! We sail home from Costa Rica in spring and could bring you 10 kg of cocoa "
                                "beans. Shall we stay and help you make chocolate?",
                )
                Contribution.objects.get_or_create(match=delivery.handover_match, listing=chocolate)
                deliveries.picked_up(delivery)
                deliveries.handed_over(delivery)
        handover = delivery.handover_match if delivery is not None else None
        if delivery is not None:
            Match.objects.filter(pk=delivery.pickup_match_id).update(
                status=Match.STATUS_ACCEPTED, created_at=at(-300, 18, 40), responded_at=at(-299, 6, 12),
                proposed_date=at(-220, 6, 30),
            )
            Match.objects.filter(pk=delivery.handover_match_id).update(
                status=Match.STATUS_ACCEPTED, created_at=at(-300, 18, 44), responded_at=at(-297, 21, 3),
                proposed_date=at(-171, 17, 20),
            )
            Delivery.objects.filter(pk=delivery.pk).update(picked_up_at=at(-220, 6, 30), delivered_at=at(-171, 17, 20))

        # What they wrote afterwards, at the stops where it happened
        joined = {t.user_id: t.match for t in atlantic.travellers.exclude(match=None).select_related("match")}
        crew = [jules, diego, sam, freja]
        for spec in [
            # The farm, the group and the yoga, after the month at Cacao Tierra Viva
            dict(author=valeria, subject=atlantic, match=visit, created_at=at(-214, 19, 5), photo="cacao_pod_open.jpg",
                 people=crew,
                 text="They came up the forest path at dusk with four duffel bags, a guitar with three strings and the "
                      "smell of five months at sea. For a month they cut pods with us at sunrise, carried them out of the "
                      "forest in baskets, turned the beans in the fermentation boxes every second day and learned to "
                      "tell by the smell when they are ready. Diego sang to the cacao trees, Sam fixed our solar dryer, "
                      "Freja mended every hammock on the deck, Jules wrote every bean count in a notebook. On the last "
                      "night we opened the first pod of the new harvest together, and I told them what my grandmother "
                      "told me: cacao is a gift you only keep by passing it on. They took ten kilos of it to Portugal."),
            dict(author=jules, subject=cacao, match=visit, created_at=at(-211, 7, 48), photo="cocoa_beans_drying.jpg",
                 text="I planned this tour for a year at my kitchen table in Montpellier, and nothing I planned came "
                      "close to the farm. At 4:30 the howler monkeys woke us, at five we were in the forest with "
                      "machetes and baskets. We learned to cut a pod without hurting the cushion where the next flowers "
                      "grow, to scoop out the beans, to turn the fermentation boxes, to spread the beans on the deck and "
                      "rake them twice a day in the sun. Six families, seventeen people, six children who beat us at "
                      "every card game. A month went by like a week. If you ever get the chance to stay at Cacao "
                      "Tierra Viva: go, and stay longer than you planned."),
            dict(author=diego, subject=yoga, match=visit, created_at=at(-209, 6, 30), photo="yoga_sunset.jpg",
                 text="I'm a shepherd, not a yogi: my downward dog looks like an upset goat. But every morning after "
                      "the harvest the farm's people unrolled their mats on the beach below the farm, and after five "
                      "months on a boat my back said yes before I did. They teach it slowly, with jokes, and the sea "
                      "counts the breaths. By the end of the month I could touch my toes and hold the tree while a "
                      "pelican watched. I still greet the sun every morning, now with goats."),
            dict(author=sam, subject=cacao, match=visit, created_at=at(-207, 16, 2),
                 text="Their solar dryer had a loose connection and a family of geckos living in the inverter. We fixed "
                      "the one and found a new home for the others. In return I learned more about patience from a "
                      "fermentation box than from any office I ever worked in. Warm, wise, funny people. The "
                      "bureaucracy here is run by howler monkeys, and it works better than ours."),
            # Freja got off at home in the Azores
            dict(author=freja, subject=jules, match=joined.get(freja.pk), created_at=at(-180, 22, 10),
                 photo="horta_marina_paintings.jpg",
                 text="I was working the season at the boatyard in Horta when Jules wrote: a ketch, a crew of three, a "
                      "cacao farm on the other side of the ocean, would I skipper? I said yes before I finished reading. "
                      "In October we painted Albatroz on the harbour wall: a bird with a cocoa pod in its beak and four "
                      "names. Seven months later we sailed back into the same harbour and found it still there, a bit "
                      "faded, between a Swedish whale and a Brazilian sun. The most careful organiser I've sailed with: "
                      "every watch list, food list and harbour fee was there before we needed it, and still there was "
                      "time to look at the stars."),
            dict(author=jules, subject=freja, match=joined.get(freja.pk), created_at=at(-178, 9, 12),
                 skills=[("Sailing", CONFIRMED)],
                 text="Our skipper, from the Azores to Grenada and back again. Freja reads the weather the way other "
                      "people read the paper, reefed before every squall and knitted through the night watches until "
                      "each of us had a hat. Seven thousand miles and never a raised voice, not even at the autopilot. "
                      "If you want to cross an ocean, ask Freja, and bring wool."),
            # Albatroz back in Lisbon
            dict(author=jules, subject=boat, match=lend, created_at=at(-170, 11, 25), photo="albatroz_at_sea.jpg",
                 text="Albatroz is twelve metres of old wood and good sense: two masts, a patched mainsail, a galley "
                      "that stays level in a gale and a chart table that smells of everyone who sailed her before. She "
                      "carried us across the Atlantic and back, more than eight thousand miles, with a hold full of cocoa "
                      "beans on the way home. She leaks a little at the bow in heavy seas and likes to be talked to on "
                      "night watch. We did both: bailed, and talked. Thank you, Albatroz."),
            dict(author=nils, subject=jules, match=lend, created_at=at(-168, 18, 0), photo="lisbon_alcantara.jpg",
                 gift_names=["Sailing boat"],
                 text="I sailed the first leg to Horta with them, to see Albatroz into good hands. Jules had a list for "
                      "everything, asked about everything and wrote my answers in a notebook that now lives in her chart "
                      "table. Eight months later I stood on the pontoon in Alcântara at sunrise and watched them come "
                      "in: the mainsail patched, the crew brown and thin and laughing, a jar of cocoa nibs for me in the "
                      "cockpit. The first thing I asked was whether she had been happy. She was. Lend your boat to "
                      "people like these."),
            # The beans reached Ana in Évora and became chocolate, made together
            dict(author=ana, subject=atlantic, match=handover, created_at=at(-163, 10, 45), people=[jules, diego, sam],
                 gift_names=["Cocoa beans"],
                 text="Ten kilos of cocoa beans came to the Alentejo by sail, without a drop of diesel, and the crew put "
                      "them into my hands on the station platform in Évora, still smelling of the farm. Then they stayed "
                      "a week and made chocolate with me. We roasted the beans in the neighbour's bread oven, cracked "
                      "them and blew away the shells with a hairdryer in the yard, and ground them for two days in a "
                      "borrowed stone grinder until the whole street smelled of it. Diego sang, Sam rewired the grinder "
                      "twice, Jules wrote down every temperature. The first bars went to everyone who had a hand in "
                      "it: the crew, the farm, Nils, Freja on the Azores. Our group chat finally agreed on something: "
                      "we're doing this again."),
            dict(author=jules, subject=ana, match=handover, created_at=at(-162, 20, 15), gift_names=["Cocoa beans"],
                 text="Ana met us at the station with a handcart and a speech that had clearly been practised. The "
                      "kitchen of a village that doesn't exist yet already feels like one: neighbours coming in to "
                      "taste, children stealing nibs, everyone arguing about how dark is dark enough. Patient, generous, "
                      "and the best chocolate teacher I could have wished for, for beans we had carried so far."),
            dict(author=jules, subject=chocolate, match=handover, created_at=at(-161, 15, 30), photo="chocolate.jpg",
                 text="Seventy percent, stone-ground, a little rough, tasting of smoke, salt and something I can only "
                      "call the sea. The best chocolate I have ever eaten, and I know I'm not objective: I watched these "
                      "beans ferment in Talamanca, carried them across the Atlantic and roasted them in a bread oven in "
                      "Évora. Ana wraps each bar in a page of an old road map. Mine is the Azores."),
            # Diego and Sam, at the end of the tour
            dict(author=diego, subject=jules, match=joined.get(diego.pk), created_at=at(-160, 8, 0),
                 text="Jules asked me along for my pump skills and kept me despite my singing. Nine months, two ocean "
                      "crossings, one farm, one chocolate kitchen, and everything worked out because someone had thought "
                      "of it first. From Évora I hitchhiked home to my goats, smelling of chocolate. They have forgiven me."),
            dict(author=sam, subject=jules, match=joined.get(sam.pk), created_at=at(-158, 21, 40),
                 text="I was in Las Palmas looking for any boat going west, sitting in the marina bar behind a sign that "
                      "said \"electrics, cooking, cheerful\". Jules sat down and asked whether I'd ever been seasick. "
                      "\"Not yet,\" I said. Three weeks later we saw Grenada. Thank you for taking a stranger from a bar "
                      "across an ocean. The printer at home is still possessed, and I no longer mind."),
        ]:
            if spec["match"] is not None:
                self._seed_reference(impression=P, share=True, **spec)

        # The guestbook: the travellers' own entries, and people they met on the way
        bjorn, luna = users["bjorn@ecobasa.demo"], users["luna@ecobasa.demo"]
        for spec in [
            dict(author=bjorn, place=stops[1], created_at=at(-400, 18, 22),
                 text="I was on holiday in Horta, looking at the paintings on the harbour wall, when four people with "
                      "paint pots asked me to hold the ladder. An hour later I was painting the cocoa pod in the "
                      "albatross's beak. They're sailing to a cacao farm in Costa Rica. I'm going back to my goats in "
                      "Bautzen. Not sure which of us is braver."),
            dict(author=jules, place=stops[2], created_at=at(-370, 22, 5),
                 text="Day 26 in Las Palmas. The marina is a village of a thousand boats, all waiting for the same "
                      "wind. We scrubbed the hull, sewed the sail cover, bought 40 kg of rice and 200 eggs (each one "
                      "turned every two days, Freja insists), and found Sam behind a cardboard sign in the marina bar. "
                      "The trade winds are filling in. We leave on Saturday."),
            dict(author=diego, place=stops[3], created_at=at(-335, 7, 10),
                 text="Landfall. Twenty-one days of blue and then, at dawn, a green smudge that smelled of earth and "
                      "flowers from ten miles away. We anchored in St. George's, swam around Albatroz three times and "
                      "ate a whole pineapple each, standing in the water. Freja cried a little. So did I."),
            dict(author=luna, place=stops[3], created_at=at(-330, 12, 40), pending=True,
                 text="Met this crew at the fish market in St. George's, swapping eggs for nutmeg. Lovely people, "
                      "terrible singer. Fair winds!"),
        ]:
            self._seed_reference(subject=atlantic, impression=P, share=not spec.get("pending"), **spec)

    def _remove_tour(self, tour):
        """A demo tour with everything that happened on it: its matches and references,
        and what it covered given back."""
        from gift_economy.matches.models import Match
        from tours.timeline import tour_match_ids

        ids = tour_match_ids(tour, tour.ordered_stops())
        given = Listing.objects.filter(contributions__match__in=ids).exclude(covered_at=None)
        Reference.objects.filter(
            Q(match__in=ids) | Q(content_type=ContentType.objects.get_for_model(tour), object_id=str(tour.pk)),
        ).delete()
        given.update(covered_at=None)
        Match.objects.filter(pk__in=ids).delete()
        tour.delete()

    def _seed_tour_need(self, tour, title, kind, skill=None, **fields):
        Listing.objects.get_or_create(
            tour=tour, type=Listing.TYPE_WISH, title=title,
            defaults={"kind": kind, "skill": get_or_create_skill(skill)[0] if skill else None, **fields},
        )

    def _seed_visit(self, tour, index, status, message):
        """The tour asks a stop's host to take the group (tours.visits.ask_host)."""
        from gift_economy.matches.models import Match
        from tours.visits import ask_host

        stops = tour.ordered_stops()
        if len(stops) <= index or stops[index].visit_match_id or not stops[index].can_ask_host:
            return
        stop = stops[index]
        match = ask_host(stop, tour.organiser, message=message, stay_from=stop.arrive_on, stay_to=stop.leave_on)
        if status in (Match.STATUS_ACCEPTED, Match.STATUS_DECLINED) and match.status != status:
            match.status = status
            match.responded_at = timezone.now()
            match.save()

    def _seed_join(self, tour, user, start, end, status, message):
        from gift_economy.matches.models import Match
        from tours.models import Traveller

        stops = tour.ordered_stops()
        if len(stops) <= end or tour.travellers.filter(user=user).exists():
            return
        match = Match(from_user=user, recipient=tour.organiser, message=message, status=status, location_type="")
        match.target = tour
        if status == Match.STATUS_ACCEPTED:
            match.responded_at = timezone.now()
        match.save()
        Traveller.objects.create(tour=tour, user=user, match=match, from_stop=stops[start], to_stop=stops[end])

