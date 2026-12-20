"""Idempotent database seed data for retailers and Indian wholesale FMCG SKUs."""

import uuid
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

SEED_RETAILERS = [
    {
        "shop_name": "Sri Lakshmi Kirana",
        "phone": "+919848011111",
        "preferred_lang": "te-IN",
        "typical_items_note": "Usually orders Freedom Oil 1L, Madhur Sugar 5kg, Aashirvaad Salt 1kg, Tata Tea Gold",
    },
    {
        "shop_name": "Gupta General Store",
        "phone": "+919811022222",
        "preferred_lang": "hi-IN",
        "typical_items_note": "Usually orders Surf Excel 1kg, Tata Salt 1kg, Parle-G Gold Case, Red Label Tea",
    },
    {
        "shop_name": "Metro Mini Mart",
        "phone": "+919820033333",
        "preferred_lang": "en-IN",
        "typical_items_note": "Usually orders Amul Taaza 1L, Amul Gold 1L, Maggi Masala 12-Pack, Colgate 200g",
    },
]

SEED_PRODUCTS = [
    # Ambiguous detergents + Hindi/Telugu aliases
    {
        "name": "Surf Excel",
        "brand": "Surf Excel",
        "variant": "Quick Wash",
        "unit": "500g",
        "category": "Detergent",
        "aliases": ["surf", "surf excel", "surf excel 500g", "chota surf", "sabun", "sabbu", "detergent", "सर्फ", "सर्फ एक्सेल", "साबुन", "సర్ఫ్", "సబ్బు"],
        "price_paise": 7200,
        "stock": 25,
    },
    {
        "name": "Surf Excel",
        "brand": "Surf Excel",
        "variant": "Quick Wash",
        "unit": "1kg",
        "category": "Detergent",
        "aliases": ["surf", "surf excel", "surf excel 1kg", "bada surf", "sabun", "sabbu", "detergent", "सर्फ", "सर्फ एक्सेल", "साबुन", "సర్ఫ్", "సబ్బు"],
        "price_paise": 13800,
        "stock": 18,
    },
    {
        "name": "Wheel",
        "brand": "Wheel",
        "variant": "Active Lemon",
        "unit": "1kg",
        "category": "Detergent",
        "aliases": ["wheel", "wheel 1kg", "wheel powder", "sasta sabun", "sabun", "sabbu", "detergent", "व्हील", "सर्फ", "साबुन", "సబ్బు"],
        "price_paise": 6400,
        "stock": 40,
    },
    # Ambiguous dairy
    {
        "name": "Amul Taaza",
        "brand": "Amul",
        "variant": "Toned Milk",
        "unit": "1L",
        "category": "Dairy",
        "aliases": ["amul", "amul taaza", "taaza", "toned milk", "doodh", "paalu", "milk", "दूध", "अमूल", "ताज़ा", "పాలు", "అమూల్"],
        "price_paise": 6800,
        "stock": 30,
    },
    {
        "name": "Amul Gold",
        "brand": "Amul",
        "variant": "Full Cream",
        "unit": "1L",
        "category": "Dairy",
        "aliases": ["amul", "amul gold", "gold milk", "full cream", "doodh", "paalu", "milk", "दूध", "अमूल", "गोल्ड", "పాలు", "అమూల్"],
        "price_paise": 7600,
        "stock": 24,
    },
    # Ambiguous salt + namak / uppu
    {
        "name": "Tata Salt",
        "brand": "Tata",
        "variant": "Iodised",
        "unit": "1kg",
        "category": "Staples",
        "aliases": ["tata salt", "tata namak", "namak", "uppu", "salt", "नमक", "टाटा नमक", "టాటా ఉప్పు", "ఉప్పు"],
        "price_paise": 2600,
        "stock": 50,
    },
    {
        "name": "Aashirvaad Salt",
        "brand": "Aashirvaad",
        "variant": "Iodised",
        "unit": "1kg",
        "category": "Staples",
        "aliases": ["aashirvaad salt", "aashirvaad namak", "namak", "uppu", "salt", "नमक", "आशीर्वाद नमक", "ఆశీర్వాద్ ఉప్పు", "ఉప్పు"],
        "price_paise": 2400,
        "stock": 35,
    },
    # Cooking oils: low stock (2), out of stock (0), and clear in-stock substitute
    {
        "name": "Fortune Sunlite",
        "brand": "Fortune",
        "variant": "Refined Sunflower Oil",
        "unit": "1L",
        "category": "Cooking Oil",
        "aliases": ["fortune", "fortune oil", "sunflower oil", "tel", "nune", "cooking oil", "तेल", "फॉर्च्यून", "ऑइल", "నూనె", "వంట నూనె"],
        "price_paise": 14200,
        "stock": 2,
    },
    {
        "name": "Saffola Gold",
        "brand": "Saffola",
        "variant": "Blended Healthy Oil",
        "unit": "1L",
        "category": "Cooking Oil",
        "aliases": ["saffola", "saffola gold", "tel", "nune", "cooking oil", "तेल", "सफोला", "ऑइल", "నూనె", "వంట నూనె"],
        "price_paise": 18500,
        "stock": 0,
    },
    {
        "name": "Freedom",
        "brand": "Freedom",
        "variant": "Refined Sunflower Oil",
        "unit": "1L",
        "category": "Cooking Oil",
        "aliases": ["freedom", "freedom oil", "sunflower oil", "tel", "nune", "cooking oil", "तेल", "फ्रीडम", "ऑइल", "నూనె", "వంట నూనె"],
        "price_paise": 13600,
        "stock": 32,
    },
    # Sugar (cheeni / panchadara)
    {
        "name": "Madhur",
        "brand": "Madhur",
        "variant": "Pure Sugar",
        "unit": "1kg",
        "category": "Staples",
        "aliases": ["madhur", "cheeni", "chini", "panchadara", "sugar", "sugar 1kg", "चीनी", "शक्कर", "चक्कर", "చక్కెర", "పంచదార"],
        "price_paise": 4900,
        "stock": 45,
    },
    {
        "name": "Madhur",
        "brand": "Madhur",
        "variant": "Pure Sugar",
        "unit": "5kg",
        "category": "Staples",
        "aliases": ["madhur", "cheeni", "chini", "panchadara", "sugar 5kg", "bada cheeni", "चीनी", "शक्कर", "చక్కెర", "పంచదార"],
        "price_paise": 23500,
        "stock": 16,
    },
    # Tea, biscuits, noodles, personal care
    {
        "name": "Tata Tea Gold",
        "brand": "Tata",
        "variant": "Leaf Tea",
        "unit": "250g",
        "category": "Beverages",
        "aliases": ["tata tea", "tata tea gold", "chai", "chai patti", "chaha pudi", "tea", "tea powder", "चाय", "चाय पत्ती", "టీ", "చాయ్"],
        "price_paise": 14500,
        "stock": 22,
    },
    {
        "name": "Red Label",
        "brand": "Brooke Bond",
        "variant": "Natural Care",
        "unit": "250g",
        "category": "Beverages",
        "aliases": ["red label", "chai", "chai patti", "chaha pudi", "tea", "tea powder", "चाय", "चाय पत्ती", "रेड लेबल", "టీ"],
        "price_paise": 13500,
        "stock": 28,
    },
    {
        "name": "Parle-G",
        "brand": "Parle",
        "variant": "Gold Case (24 Packs)",
        "unit": "1 Case",
        "category": "Biscuits",
        "aliases": ["parle", "parle g", "parle-g", "biscuit", "biskut", "बिस्कुट", "पार्ले जी", "బిస్కెట్"],
        "price_paise": 22000,
        "stock": 30,
    },
    {
        "name": "Maggi",
        "brand": "Nestle",
        "variant": "Masala 12-Pack",
        "unit": "840g",
        "category": "Instant Food",
        "aliases": ["maggi", "noodles", "masala maggi", "maggi pack", "मैगी", "नूडल्स", "మ్యాగీ"],
        "price_paise": 16800,
        "stock": 25,
    },
    {
        "name": "Lux",
        "brand": "Lux",
        "variant": "Soft Touch (Pack of 4)",
        "unit": "4x150g",
        "category": "Personal Care",
        "aliases": ["lux", "lux soap", "nahane ka sabun", "sabun", "sabbu", "soap", "साबुन", "लक्स", "సబ్బు"],
        "price_paise": 14800,
        "stock": 20,
    },
    {
        "name": "Colgate",
        "brand": "Colgate",
        "variant": "Strong Teeth",
        "unit": "200g",
        "category": "Personal Care",
        "aliases": ["colgate", "toothpaste", "paste", "manjan", "कोलगेट", "पेस्ट", "टूथपेस्ट", "కోల్గేట్"],
        "price_paise": 10800,
        "stock": 26,
    },
]


async def seed_database(pool: AsyncConnectionPool) -> None:
    """Seed retailers, FMCG catalogue, and one historical sample order idempotently."""
    async with pool.connection() as conn:
        for retailer in SEED_RETAILERS:
            await conn.execute(
                """
                INSERT INTO retailers (shop_name, phone, preferred_lang, typical_items_note)
                VALUES (%(shop_name)s, %(phone)s, %(preferred_lang)s, %(typical_items_note)s)
                ON CONFLICT (phone) DO UPDATE
                SET preferred_lang = CASE
                    WHEN retailers.preferred_lang NOT IN ('te-IN', 'hi-IN', 'en-IN') THEN EXCLUDED.preferred_lang
                    ELSE retailers.preferred_lang
                END
                """,
                retailer,
            )

        for product in SEED_PRODUCTS:
            await conn.execute(
                """
                INSERT INTO products (name, brand, variant, unit, category, aliases, price_paise, stock, is_active)
                VALUES (%(name)s, %(brand)s, %(variant)s, %(unit)s, %(category)s, %(aliases)s, %(price_paise)s, %(stock)s, TRUE)
                ON CONFLICT (name, variant, unit) DO UPDATE SET aliases = EXCLUDED.aliases
                """,
                product,
            )

        # Seed a single historical order from 3 days ago (does not inflate Today's Orders KPI)
        # so identify_retailer returns real past-order context on first demo run.
        hist_call_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
        existing = await (
            await conn.execute("SELECT id FROM call_sessions WHERE id = %s", (hist_call_id,))
        ).fetchone()
        if not existing:
            r_row = await (
                await conn.execute("SELECT id, phone FROM retailers WHERE phone = %s", ("+919848011111",))
            ).fetchone()
            p_row = await (
                await conn.execute(
                    "SELECT id, name, variant, unit, price_paise FROM products WHERE name = %s AND unit = %s",
                    ("Freedom", "1L"),
                )
            ).fetchone()
            if r_row and p_row:
                await conn.execute(
                    """
                    INSERT INTO call_sessions (id, retailer_id, caller_phone, language, status, started_at, ended_at)
                    VALUES (%s, %s, %s, 'te-IN', 'completed', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days')
                    """,
                    (hist_call_id, r_row["id"], r_row["phone"]),
                )
                label = f"{p_row['name']} {p_row['variant']} {p_row['unit']}"
                qty = 5
                total = p_row["price_paise"] * qty
                ord_row = await (
                    await conn.execute(
                        """
                        INSERT INTO orders (call_id, retailer_id, status, delivery_note, subtotal_paise, total_paise, idempotency_key, created_at, confirmed_at)
                        VALUES (%s, %s, 'confirmed', 'Morning van delivery', %s, %s, 'seed-historical-1', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days')
                        RETURNING id
                        """,
                        (hist_call_id, r_row["id"], total, total),
                    )
                ).fetchone()
                await conn.execute(
                    """
                    INSERT INTO order_items (order_id, call_id, product_id, product_label, quantity, unit_price_paise)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (ord_row["id"], hist_call_id, p_row["id"], label, qty, p_row["price_paise"]),
                )
                await conn.execute(
                    """
                    INSERT INTO call_events (call_id, event_type, severity, payload_json, created_at)
                    VALUES (%s, 'seed_historical_order', 'info', %s, NOW() - INTERVAL '3 days')
                    """,
                    (hist_call_id, Jsonb({"order_id": ord_row["id"], "note": "Historical baseline order"})),
                )


async def get_stt_keyterms(pool: AsyncConnectionPool, limit: int = 50) -> list[str]:
    """Build up to 50 keyterms covering all active SKU brands/names first, then round-robin Indian aliases."""
    async with pool.connection() as conn:
        rows = await (
            await conn.execute(
                "SELECT name, brand, aliases FROM products WHERE is_active = TRUE ORDER BY id"
            )
        ).fetchall()

    seen: set[str] = set()
    terms: list[str] = []

    def _add(term: str) -> bool:
        clean = term.strip()
        if clean and len(clean) <= 64 and clean.lower() not in seen:
            seen.add(clean.lower())
            terms.append(clean)
            return len(terms) >= limit
        return False

    # Pass 1: Every product name and brand across the entire catalogue
    for row in rows:
        if _add(row["name"]) or _add(row["brand"]):
            return terms

    # Pass 2: Round-robin aliases so Hindi/Telugu/Kannada terms from every SKU fit inside 50 slots
    max_aliases = max((len(row["aliases"] or []) for row in rows), default=0)
    for idx in range(max_aliases):
        for row in rows:
            aliases = row["aliases"] or []
            if idx < len(aliases):
                if _add(aliases[idx]):
                    return terms
    return terms

