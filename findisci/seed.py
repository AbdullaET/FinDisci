"""Default categories and keyword rules. Safe to run more than once."""

from .extensions import db
from .models import Category, CategoryKeyword

DEFAULT_KEYWORDS = {
    "Eating out": ["SWIGGY", "ZOMATO", "DOMINOS", "MCDONALDS", "STARBUCKS", "KFC", "EATSURE"],
    "Groceries": ["BIGBASKET", "BLINKIT", "ZEPTO", "DMART", "INSTAMART", "JIOMART"],
    "Transport": ["UBER", "OLA", "RAPIDO", "IRCTC", "FASTAG", "HPCL", "BPCL", "IOCL", "METRO"],
    "Shopping": ["AMAZON", "FLIPKART", "MYNTRA", "AJIO", "NYKAA", "MEESHO"],
    "Bills & utilities": ["AIRTEL", "JIO", "VODAFONE", "BSNL", "ELECTRICITY", "BESCOM", "BBPS"],
    "Fun": ["NETFLIX", "SPOTIFY", "HOTSTAR", "BOOKMYSHOW", "PVR"],
    "Health": ["APOLLO", "PHARMEASY", "1MG", "NETMEDS", "PRACTO"],
    "Rent": ["RENT", "NOBROKER"],
    "Cash": ["ATM"],
    "Income": ["SALARY", "INTEREST"],
    "Transfers": ["SELF TRANSFER"],
    "Uncategorized": [],
}


def seed_defaults() -> int:
    """Add any missing default categories and keywords. Returns rows added."""
    added = 0
    existing = {c.name.lower(): c for c in Category.query.all()}
    known_keywords = {k.keyword for k in CategoryKeyword.query.all()}
    for name, keywords in DEFAULT_KEYWORDS.items():
        category = existing.get(name.lower())
        if category is None:
            category = Category(name=name)
            db.session.add(category)
            existing[name.lower()] = category
            added += 1
        for keyword in keywords:
            if keyword not in known_keywords:
                db.session.add(CategoryKeyword(keyword=keyword, category=category))
                known_keywords.add(keyword)
                added += 1
    db.session.commit()
    return added
