"""
One-time setup script for the CSC Calendar mock API.

Creates the MySQL database, schema and seeds ~80 realistic movie titles
plus supporting data. Also creates a dummy .token_cache.json so the
agent never opens the Okta browser in demo mode.

Run once:
    uv run src/agent/setup_mock_db.py
"""

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import (
    Column, Date, DateTime, Float, Integer, String, Text,
    create_engine, text,
)
from sqlalchemy.orm import DeclarativeBase, Session

load_dotenv(override=True)

MOCK_DB_URL   = os.getenv("MOCK_DB_URL", "mysql+pymysql://root:root@localhost:3306/csc_mock")
TOKEN_CACHE   = Path(os.getenv("TOKEN_CACHE_FILE", ".token_cache.json"))
ROOT_DB_URL   = MOCK_DB_URL.rsplit("/", 1)[0]          # without the db name
DB_NAME       = MOCK_DB_URL.rsplit("/", 1)[1].split("?")[0]


# ── ORM models ────────────────────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


class Title(Base):
    __tablename__ = "titles"
    titleId        = Column(Integer, primary_key=True, autoincrement=True)
    titleName      = Column(String(200), nullable=False)
    distributor    = Column(String(10))   # WB, PMT, UNI, DIS, SON
    genre          = Column(String(50))
    releaseDate    = Column(Date)
    theatricalDate = Column(Date)
    boxOffice      = Column(Float, default=0)
    windowDays     = Column(Integer, default=90)
    status         = Column(String(30), default="Confirmed")
    territory      = Column(String(10), default="US")
    notes          = Column(Text, default="")


class Event(Base):
    __tablename__ = "events"
    eventId    = Column(Integer, primary_key=True, autoincrement=True)
    titleId    = Column(Integer)
    titleName  = Column(String(200))
    eventType  = Column(String(50))   # Theatrical, VOD, PVOD, PEST, Streaming
    eventDate  = Column(Date)
    windowDays = Column(Integer, default=0)
    distributor = Column(String(10))


class UserProfile(Base):
    __tablename__ = "users"
    userId    = Column(Integer, primary_key=True, autoincrement=True)
    email     = Column(String(100))
    name      = Column(String(100))
    role      = Column(String(50))
    territory = Column(String(10), default="US")


class FilterOption(Base):
    __tablename__ = "filters"
    filterId     = Column(Integer, primary_key=True, autoincrement=True)
    filterType   = Column(String(50))   # genre, distributor, territory, status
    filterValue  = Column(String(50))
    displayName  = Column(String(100))


class Assumption(Base):
    __tablename__ = "assumptions"
    assumptionId = Column(Integer, primary_key=True, autoincrement=True)
    category     = Column(String(50))
    description  = Column(Text)
    value        = Column(String(200))
    updatedAt    = Column(DateTime, default=datetime.now)


# ── Seed data ─────────────────────────────────────────────────────────────────

def _d(days_from_today: int) -> date:
    return date.today() + timedelta(days=days_from_today)


TITLES_SEED = [
    # (titleName, distributor, genre, rel_offset_days, theatrical_offset, box_office_M, window_days, status)
    ("Aquaman 3: Deep Rising",          "WB",  "Action",    10,  -50,  142.5, 75,  "Confirmed"),
    ("Joker: Folie à Deux",             "WB",  "Drama",    -30,  -90,   58.2, 68,  "Confirmed"),
    ("Dune: Messiah",                   "WB",  "Sci-Fi",    45, -120,  198.7, 90,  "Confirmed"),
    ("The Batman 2",                    "WB",  "Action",    90,  -30,  212.3, 85,  "Pending"),
    ("Wonka 2",                         "WB",  "Comedy",   -60, -150,   73.1, 60,  "Confirmed"),
    ("Furiosa Returns",                 "WB",  "Action",   120,  -15,  167.4, 80,  "Confirmed"),
    ("Godzilla x Kong: New Empire 2",   "WB",  "Action",   -15,  -75,  135.9, 72,  "Confirmed"),
    ("Magic Mike 4",                    "WB",  "Drama",    -90, -180,   22.4, 45,  "Confirmed"),
    ("Road House 2",                    "WB",  "Thriller",  30,  -45,   88.6, 70,  "Pending"),
    ("Mortal Kombat 2",                 "WB",  "Action",    60,  -20,   95.2, 75,  "Confirmed"),

    ("Mission Impossible 9",            "PMT", "Action",    20,  -40,  289.5, 90,  "Confirmed"),
    ("Sonic the Hedgehog 4",            "PMT", "Comedy",   -45, -105,  118.7, 60,  "Confirmed"),
    ("Running Man, The",                "PMT", "Suspense",  -5,  -73,   37.8, 68,  "Confirmed"),
    ("Spongebob: Search for Squarepants","PMT","Comedy",   -5,  -38,   63.9, 33,  "Confirmed"),
    ("Transformers: Rise Again",        "PMT", "Action",    75,  -10,  223.4, 85,  "Pending"),
    ("Top Gun: Redemption",             "PMT", "Action",   -20,  -80,  175.2, 78,  "Confirmed"),
    ("A Quiet Place 4",                 "PMT", "Horror",    40,  -25,   88.9, 65,  "Confirmed"),
    ("Smile 3",                         "PMT", "Horror",   -55, -115,   66.3, 55,  "Confirmed"),
    ("Star Trek Beyond 2",              "PMT", "Sci-Fi",   100,  -60,  142.1, 80,  "Pending"),
    ("Gladiator III",                   "PMT", "Drama",    -70, -160,  201.8, 90,  "Confirmed"),

    ("Fast & Furious 12",               "UNI", "Action",    15,  -35,  312.7, 88,  "Confirmed"),
    ("Despicable Me 5",                 "UNI", "Comedy",   -25,  -85,  255.4, 70,  "Confirmed"),
    ("Jurassic World 4",                "UNI", "Action",    55,  -5,   278.3, 90,  "Pending"),
    ("The Mummy Returns Again",         "UNI", "Horror",   -80, -170,   45.6, 55,  "Confirmed"),
    ("Wicked: Part Two",                "UNI", "Musical",  -10,  -70,  184.9, 82,  "Confirmed"),
    ("Five Nights at Freddy's 3",       "UNI", "Horror",    35,  -30,   77.2, 60,  "Confirmed"),
    ("M3GAN 3",                         "UNI", "Sci-Fi",   -40, -100,   52.8, 50,  "Confirmed"),
    ("Oppenheimer 2",                   "UNI", "Drama",   130,  -90,  345.6, 95,  "Pending"),
    ("The Super Mario Bros 3",          "UNI", "Comedy",    80,  -20,  298.1, 85,  "Confirmed"),
    ("Insidious 7",                     "UNI", "Horror",   -65, -125,   43.7, 48,  "Confirmed"),

    ("Moana 3",                         "DIS", "Animation", 25,  -55,  267.3, 80,  "Confirmed"),
    ("Avengers: Secret Wars",           "DIS", "Action",   150,  -60,  512.8, 95,  "Confirmed"),
    ("Black Panther 3",                 "DIS", "Action",    -35, -95,  241.7, 88,  "Confirmed"),
    ("Frozen 3",                        "DIS", "Animation", 200,-100,  389.5, 90,  "Pending"),
    ("Indiana Jones 6",                 "DIS", "Adventure", -50,-110,   98.4, 72,  "Confirmed"),
    ("Strange World 2",                 "DIS", "Animation",  65,  -25,  67.3, 70,  "Confirmed"),
    ("Doctor Strange 4",                "DIS", "Action",   110,  -45,  189.6, 85,  "Pending"),
    ("The Marvels 2",                   "DIS", "Action",    -15,  -75, 111.2, 75,  "Confirmed"),
    ("Raya and the Last Dragon 2",      "DIS", "Animation",  85,  -30,  145.8, 80,  "Confirmed"),
    ("Captain America 5",               "DIS", "Action",    -75,-135,  234.5, 90,  "Confirmed"),

    ("Spider-Man Beyond the Spider-Verse","SON","Animation",  5,  -65,  421.3, 92,  "Confirmed"),
    ("Venom 4",                         "SON", "Action",    -20,  -80,  139.7, 75,  "Confirmed"),
    ("Morbius 2",                       "SON", "Action",    50,  -10,   62.4, 60,  "Confirmed"),
    ("Ghostbusters 5",                  "SON", "Comedy",   -45, -105,   87.6, 65,  "Confirmed"),
    ("Uncharted 2",                     "SON", "Adventure", 95,  -50,  118.9, 78,  "Pending"),
    ("Gran Turismo 2",                  "SON", "Action",   -60, -120,   43.2, 55,  "Confirmed"),
    ("Madame Web 2",                    "SON", "Action",    70,  -15,   38.7, 50,  "Pending"),
    ("Bad Boys 5",                      "SON", "Action",   -30,  -90,  193.4, 80,  "Confirmed"),
    ("Equalizer 4",                     "SON", "Thriller",  115, -55,  101.8, 72,  "Confirmed"),
    ("Kraven the Hunter 2",             "SON", "Action",    -85,-145,   51.3, 58,  "Confirmed"),

    ("Paddington in Peru 2",            "WB",  "Comedy",   -50,-110,   88.4, 65,  "Confirmed"),
    ("Wonka 3",                         "WB",  "Comedy",   180, -70,   92.1, 70,  "Pending"),
    ("Scooby-Doo Live Action",          "WB",  "Comedy",   -95,-155,   34.7, 50,  "Confirmed"),
    ("The Color Purple 2",              "WB",  "Drama",    -40,-100,   67.8, 65,  "Confirmed"),
    ("Beetlejuice 3",                   "WB",  "Comedy",    70,  -20,  148.3, 75,  "Pending"),
    ("Barbie 2",                        "WB",  "Comedy",   140,  -80,  345.7, 88,  "Confirmed"),
    ("Saltburn 2",                      "WB",  "Thriller",  -75,-135,   41.2, 55,  "Confirmed"),
    ("Wonka Prequel",                   "WB",  "Musical",   230, -90,   78.4, 70,  "Pending"),
    ("The Flash 2",                     "WB",  "Action",   -100,-160,   55.1, 60,  "Confirmed"),
    ("Blue Beetle 2",                   "WB",  "Action",    160,  -50, 112.6, 78,  "Pending"),

    ("Paw Patrol 3",                    "PMT", "Animation", -35,  -95,  78.9, 55,  "Confirmed"),
    ("IF 2",                            "PMT", "Comedy",    45,  -20,  103.4, 68,  "Confirmed"),
    ("Smile: The Final Chapter",        "PMT", "Horror",   -85,-145,   58.7, 55,  "Confirmed"),
    ("Transformers: The Movie",         "PMT", "Action",   175,  -65,  267.3, 88,  "Pending"),
    ("Sonic 5",                         "PMT", "Comedy",   105,  -35,  142.8, 72,  "Confirmed"),
    ("G.I. Joe 4",                      "PMT", "Action",   -55,-115,   89.5, 68,  "Confirmed"),
    ("Mean Girls 2",                    "PMT", "Comedy",   -70,-130,   44.3, 55,  "Confirmed"),

    ("Everything Everywhere 3",         "UNI", "Sci-Fi",    55,  -25,  218.9, 80,  "Confirmed"),
    ("Nope 2",                          "UNI", "Horror",   -90,-150,   67.4, 60,  "Confirmed"),
    ("Get Out 3",                       "UNI", "Horror",    80,  -30,  189.2, 78,  "Pending"),
    ("Halloween Ends Again",            "UNI", "Horror",   -40, -100,  55.6, 52,  "Confirmed"),
    ("Knock at the Cabin 2",            "UNI", "Thriller",  120,  -50,  78.3, 65,  "Confirmed"),

    ("Deadpool & Wolverine 2",          "DIS", "Action",    35,  -15,  412.6, 90,  "Confirmed"),
    ("Luca 2",                          "DIS", "Animation", -60,-120,  154.7, 75,  "Confirmed"),
    ("Soul 2",                          "DIS", "Animation", 165,  -75,  231.8, 82,  "Pending"),
    ("Lightyear 2",                     "DIS", "Animation",  -25,  -85,  98.4, 68,  "Confirmed"),
    ("Elemental 2",                     "DIS", "Animation",  90,  -40,  145.3, 75,  "Confirmed"),

    # 20th Century Studios / Fox (Disney subsidiary, distributed as FOX)
    ("Avatar: Fire and Ash",            "FOX", "Sci-Fi",    20,  -40,  389.4, 90,  "Confirmed"),
    ("Kingdom of the Planet of the Apes 2","FOX","Action",  60,  -20,  178.3, 80,  "Confirmed"),
    ("Alien: Romulus 2",                "FOX", "Horror",    95,  -35,  142.7, 75,  "Confirmed"),
    ("Deadpool 4",                      "FOX", "Action",   -30,  -90,  213.8, 88,  "Confirmed"),
    ("The Maze Runner 4",               "FOX", "Sci-Fi",   -65,-125,   67.4, 60,  "Confirmed"),
    ("Bohemian Rhapsody 2",             "FOX", "Drama",    130,  -60,  201.5, 85,  "Pending"),
    ("The Martian 2",                   "FOX", "Sci-Fi",   175,  -80,  156.9, 80,  "Confirmed"),
    ("Ford v Ferrari 2",                "FOX", "Drama",    -50,-110,   88.2, 70,  "Confirmed"),
    ("Free Guy 2",                      "FOX", "Comedy",    45,  -25,  123.6, 75,  "Confirmed"),
    ("The Greatest Showman 2",          "FOX", "Musical",   80,  -40,  167.3, 80,  "Pending"),
]


FILTER_SEED = [
    ("distributor", "WB",  "Warner Bros."),
    ("distributor", "PMT", "Paramount"),
    ("distributor", "UNI", "Universal"),
    ("distributor", "DIS", "Disney"),
    ("distributor", "SON", "Sony"),
    ("distributor", "FOX", "20th Century Studios / Fox"),
    ("genre", "Action",    "Action"),
    ("genre", "Comedy",    "Comedy"),
    ("genre", "Drama",     "Drama"),
    ("genre", "Horror",    "Horror"),
    ("genre", "Sci-Fi",    "Science Fiction"),
    ("genre", "Animation", "Animation"),
    ("genre", "Thriller",  "Thriller"),
    ("genre", "Adventure", "Adventure"),
    ("genre", "Musical",   "Musical"),
    ("status", "Confirmed", "Confirmed"),
    ("status", "Pending",   "Pending"),
    ("territory", "US",  "United States"),
    ("territory", "UK",  "United Kingdom"),
    ("territory", "EU",  "Europe"),
    ("territory", "APAC","Asia Pacific"),
]

ASSUMPTION_SEED = [
    ("Window Policy",  "VOD window starts after theatrical window closes", "90 days post-theatrical"),
    ("Box Office",     "Box office figures are domestic gross in USD millions", "USD millions"),
    ("Release Dates",  "Release dates are subject to change based on market conditions", "Flexible ±2 weeks"),
    ("Territory",      "Default territory for all titles unless specified", "US"),
    ("Distributor Codes", "PMT=Paramount, WB=Warner Bros, UNI=Universal, DIS=Disney, SON=Sony", "See legend"),
]


# ── Setup functions ────────────────────────────────────────────────────────────

def create_database(root_url: str, db_name: str) -> None:
    engine = create_engine(root_url, echo=False)
    with engine.connect() as conn:
        conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4"))
    print(f"  ✓ Database '{db_name}' ready")


def create_tables(engine) -> None:
    Base.metadata.create_all(engine)
    print("  ✓ Tables created")


def seed_data(engine) -> None:
    with Session(engine) as session:
        # Clear existing data
        session.execute(text("DELETE FROM events"))
        session.execute(text("DELETE FROM titles"))
        session.execute(text("DELETE FROM users"))
        session.execute(text("DELETE FROM filters"))
        session.execute(text("DELETE FROM assumptions"))
        session.commit()

        # Seed titles + events
        for row in TITLES_SEED:
            name, dist, genre, rel_offset, theat_offset, bo, window, status = row
            rel_date    = _d(rel_offset)
            theat_date  = _d(theat_offset)
            title = Title(
                titleName=name, distributor=dist, genre=genre,
                releaseDate=rel_date, theatricalDate=theat_date,
                boxOffice=round(bo * 1_000_000),
                windowDays=window, status=status, territory="US",
            )
            session.add(title)
            session.flush()

            session.add(Event(
                titleId=title.titleId, titleName=name,
                eventType="Theatrical", eventDate=theat_date,
                windowDays=window, distributor=dist,
            ))
            session.add(Event(
                titleId=title.titleId, titleName=name,
                eventType="VOD", eventDate=rel_date,
                windowDays=window, distributor=dist,
            ))

        # Seed user
        session.add(UserProfile(
            email="demo.user@wbd.com", name="Demo User",
            role="Content Manager", territory="US",
        ))

        # Seed filters
        for ftype, fval, fname in FILTER_SEED:
            session.add(FilterOption(filterType=ftype, filterValue=fval, displayName=fname))

        # Seed assumptions
        for cat, desc, val in ASSUMPTION_SEED:
            session.add(Assumption(category=cat, description=desc, value=val,
                                   updatedAt=datetime.now(timezone.utc)))

        session.commit()
    print(f"  ✓ Seeded {len(TITLES_SEED)} titles ({len(TITLES_SEED)*2} events), "
          f"{len(FILTER_SEED)} filters, {len(ASSUMPTION_SEED)} assumptions")


def create_dummy_token() -> None:
    if TOKEN_CACHE.exists():
        print(f"  ✓ Token cache already exists at {TOKEN_CACHE} — leaving untouched")
        return
    TOKEN_CACHE.write_text(json.dumps({
        "access_token": "mock-demo-token-not-a-real-jwt",
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }, indent=2))
    print(f"  ✓ Dummy token created at {TOKEN_CACHE}")


def main() -> None:
    print("\n=== CSC Mock DB Setup ===\n")

    print("[1/4] Creating database...")
    create_database(ROOT_DB_URL, DB_NAME)

    print("[2/4] Creating tables...")
    engine = create_engine(MOCK_DB_URL, echo=False)
    create_tables(engine)

    print("[3/4] Seeding data...")
    seed_data(engine)

    print("[4/4] Creating dummy auth token...")
    create_dummy_token()

    print("\n✅ Setup complete!\n")
    print("Next steps:")
    print("  1. In .env set:  API_GATEWAY_URL=http://localhost:8000")
    print("  2. Terminal 1:   uv run src/agent/mock_api_server.py")
    print("  3. Terminal 2:   uv run src/agent/enterAutoAgent.py")
    print("\nTo switch back to real calendar:")
    print("  In .env set:  API_GATEWAY_URL=https://cscalendar-api-stage.warnerbros.com")


if __name__ == "__main__":
    main()
