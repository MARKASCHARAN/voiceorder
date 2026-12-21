from __future__ import annotations

import time
import uuid
from typing import Any

from psycopg_pool import AsyncConnectionPool

SEED_RETAILERS: list[dict[str, Any]] = [
    {
        "shop_name": "Sri Lakshmi Medicals",
        "contact_name": "Ramesh Garu",
        "phone": "+919848011111",
        "preferred_lang": "te-IN",
        "drug_license_no": "TS-HYD-20B-44102",
        "drug_license_status": "VERIFIED",
        "typical_items_note": "Dolo 650, Electral ORS 21.8g, Dettol/Savlon, Volini spray",
    },
    {
        "shop_name": "Gupta Pharma & Chemists",
        "contact_name": "Gupta Ji",
        "phone": "+919811022222",
        "preferred_lang": "hi-IN",
        "drug_license_no": "DL-NDL-20B-88914",
        "drug_license_status": "VERIFIED",
        "typical_items_note": "Dolo 650, Crocin Advance, Electral ORS, Glucon-D, Vicks",
    },
    {
        "shop_name": "Metro Health Pharmacy",
        "contact_name": "Kiran",
        "phone": "+919820033333",
        "preferred_lang": "en-IN",
        "drug_license_no": "MH-MUM-20B-10293",
        "drug_license_status": "EXPIRED",
        "typical_items_note": "Hansaplast, Betadine, OTC tablets; Form 20B/21B renewal pending",
    },
]

# 29 B2B Pharma SKUs: 24 orderable OTC/Schedule K/Wellness/Device + 1 LICENCED_SYRUP (Demo SKU)
# + 4 restricted Schedule H / Schedule H1 SKUs (orderable_by_ai=False, allow_substitution=False).
SEED_PRODUCTS: list[dict[str, Any]] = [
    # A. Fever, Pain & Relief (5 SKUs - OTC)
    {
        "name": "Dolo 650",
        "brand": "Micro Labs",
        "variant": "Paracetamol 650mg · 15 tabs",
        "unit": "15 tabs (10 strips/box)",
        "count_unit": "strip",
        "category": "Fever & Pain",
        "aliases": ["dolo", "dolo 650", "डोलो", "డోలో", "fever tablet", "paracetamol 650", "pcm 650", "paracetamol"],
        "price_paise": 2000,
        "mrp_paise": 2518,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 10,
        "batch_no": "DL2608A",
        "expiry_ym": "2028-04",
        "stock": 45,
    },
    {
        "name": "Crocin Advance",
        "brand": "Haleon",
        "variant": "Paracetamol 500mg · 20 tabs",
        "unit": "20 tabs strip",
        "count_unit": "strip",
        "category": "Fever & Pain",
        "aliases": ["crocin", "crocin advance", "क्रोसीन", "క్రోసిన్", "paracetamol 500", "pcm 500", "paracetamol"],
        "price_paise": 1600,
        "mrp_paise": 1953,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 15,
        "batch_no": "CR2605B",
        "expiry_ym": "2028-02",
        "stock": 30,
    },
    {
        "name": "Paracip 500",
        "brand": "Cipla",
        "variant": "Paracetamol 500mg · 10 tabs",
        "unit": "10 tabs strip",
        "count_unit": "strip",
        "category": "Fever & Pain",
        "aliases": ["paracip", "paracip 500", "पैरासिप", "పారాసిప్", "paracetamol 500", "pcm 500"],
        "price_paise": 800,
        "mrp_paise": 971,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "PC2511C",
        "expiry_ym": "2027-11",
        "stock": 0,
    },
    {
        "name": "Saridon New",
        "brand": "Bayer",
        "variant": "Headache Formula · 10 tabs",
        "unit": "10 tabs strip",
        "count_unit": "strip",
        "category": "Fever & Pain",
        "aliases": ["saridon", "saridon new", "headache", "सिरदर्द", "తలనొప్పి", "pain tablet"],
        "price_paise": 4400,
        "mrp_paise": 5500,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "SR2607D",
        "expiry_ym": "2028-06",
        "stock": 18,
    },
    {
        "name": "Disprin Regular 325mg",
        "brand": "Reckitt",
        "variant": "Aspirin 325mg · 10 tabs",
        "unit": "10 tabs strip",
        "count_unit": "strip",
        "category": "Fever & Pain",
        "aliases": ["disprin", "disprin 325", "डिस्प्रिन", "డిస్ప్రిన్", "aspirin", "headache"],
        "price_paise": 600,
        "mrp_paise": 707,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 25,
        "batch_no": "DP2604E",
        "expiry_ym": "2028-01",
        "stock": 25,
    },
    # B. Hydration, Rehydration & Energy (5 SKUs - Schedule K / Wellness)
    {
        "name": "Electral ORS Powder",
        "brand": "FDC",
        "variant": "21.8g Sachet",
        "unit": "21.8g sachet",
        "count_unit": "sachet",
        "category": "Hydration & ORS",
        "aliases": ["electral", "electral 21.8g", "ors", "ओआरएस", "ఓఆర్ఎస్", "electrolyte", "electrolytes", "ఎలక్ట్రోలైట్స్", "इलेक्ट्रोलाइट्स", "rehydration"],
        "price_paise": 1900,
        "mrp_paise": 2320,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 30,
        "batch_no": "EL2609F",
        "expiry_ym": "2028-05",
        "stock": 60,
    },
    {
        "name": "Electral ORS Mini",
        "brand": "FDC",
        "variant": "4.4g Sachet",
        "unit": "4.4g sachet",
        "count_unit": "sachet",
        "category": "Hydration & ORS",
        "aliases": ["electral", "electral small", "electral mini", "ors mini", "छोटा ओआरएस", "electral 4.4g", "electrolyte", "electrolytes", "ఎలక్ట్రోలైట్స్", "इलेक्ट्रोलाइट्स"],
        "price_paise": 400,
        "mrp_paise": 468,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 50,
        "batch_no": "EM2608G",
        "expiry_ym": "2028-04",
        "stock": 40,
    },
    {
        "name": "Electrokind ORS",
        "brand": "Mankind",
        "variant": "21.5g Sachet",
        "unit": "21.5g sachet",
        "count_unit": "sachet",
        "category": "Hydration & ORS",
        "aliases": ["electrokind", "electrokind 21.5g", "mankind ors", "ors", "electrolyte", "electrolytes", "ఎలక్ట్రోలైట్స్", "इलेक्ट्रोलाइट्स"],
        "price_paise": 1800,
        "mrp_paise": 2200,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 30,
        "batch_no": "EK2607H",
        "expiry_ym": "2028-03",
        "stock": 35,
    },
    {
        "name": "Glucon-D Regular Box",
        "brand": "Zydus Wellness",
        "variant": "500g Box",
        "unit": "500g box",
        "count_unit": "box",
        "category": "Hydration & ORS",
        "aliases": ["glucon d", "glucon-d", "glucon d box", "glucose", "ग्लूकोज़", "గ్లూకోజ్"],
        "price_paise": 11900,
        "mrp_paise": 14900,
        "gst_pct": 5.00,
        "schedule_type": "WELLNESS",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "GD2606J",
        "expiry_ym": "2028-02",
        "stock": 12,
    },
    {
        "name": "Glucon-D Regular Refill",
        "brand": "Zydus Wellness",
        "variant": "500g Pouch",
        "unit": "500g pouch",
        "count_unit": "pack",
        "category": "Hydration & ORS",
        "aliases": ["glucon d", "glucon d refill", "glucose pouch", "glucose refill", "ग्लूकोज़"],
        "price_paise": 7600,
        "mrp_paise": 9500,
        "gst_pct": 5.00,
        "schedule_type": "WELLNESS",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "GR2605K",
        "expiry_ym": "2028-01",
        "stock": 2,
    },
    # C. Antiseptics, Topical & Wound Care (7 SKUs)
    {
        "name": "Dettol Antiseptic Liquid",
        "brand": "Reckitt",
        "variant": "125ml",
        "unit": "125ml bottle",
        "count_unit": "bottle",
        "category": "Antiseptics & Wound Care",
        "aliases": ["dettol", "dettol 125ml", "डेटॉल", "డెటాల్", "antiseptic", "antiseptic liquid"],
        "price_paise": 7300,
        "mrp_paise": 9100,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 24,
        "batch_no": "DT2510L",
        "expiry_ym": "2027-10",
        "stock": 0,
    },
    {
        "name": "Dettol Antiseptic Liquid",
        "brand": "Reckitt",
        "variant": "500ml",
        "unit": "500ml bottle",
        "count_unit": "bottle",
        "category": "Antiseptics & Wound Care",
        "aliases": ["dettol", "dettol big", "dettol 500ml", "बड़ा डेटॉल", "antiseptic"],
        "price_paise": 23500,
        "mrp_paise": 29350,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "DB2608M",
        "expiry_ym": "2028-07",
        "stock": 14,
    },
    {
        "name": "Savlon Antiseptic Liquid",
        "brand": "ITC",
        "variant": "100ml",
        "unit": "100ml bottle",
        "count_unit": "bottle",
        "category": "Antiseptics & Wound Care",
        "aliases": ["savlon", "savlon 100ml", "सैवलॉन", "సావ్లాన్", "antiseptic"],
        "price_paise": 4600,
        "mrp_paise": 5810,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 24,
        "batch_no": "SV2609N",
        "expiry_ym": "2028-08",
        "stock": 28,
    },
    {
        "name": "Betadine 10% Solution",
        "brand": "Win-Medicare",
        "variant": "100ml",
        "unit": "100ml bottle",
        "count_unit": "bottle",
        "category": "Antiseptics & Wound Care",
        "aliases": ["betadine", "बीटाडीन", "బీటాడిన్", "povidone iodine", "antiseptic"],
        "price_paise": 8300,
        "mrp_paise": 10350,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "BT2604P",
        "expiry_ym": "2028-03",
        "stock": 10,
    },
    {
        "name": "Hydrogen Peroxide Solution",
        "brand": "Generic Pharma",
        "variant": "100ml",
        "unit": "100ml bottle",
        "count_unit": "bottle",
        "category": "Antiseptics & Wound Care",
        "aliases": ["hydrogen peroxide", "wound wash", "peroxide"],
        "price_paise": 1600,
        "mrp_paise": 2000,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 24,
        "batch_no": "HP2603Q",
        "expiry_ym": "2027-12",
        "stock": 22,
    },
    {
        "name": "Soframycin Skin Cream",
        "brand": "Sanofi",
        "variant": "30g",
        "unit": "30g tube",
        "count_unit": "tube",
        "category": "Antiseptics & Wound Care",
        "aliases": ["soframycin", "सोफ्रामाइसिन", "సోఫ్రామైసిన్", "burn cream", "skin cream"],
        "price_paise": 4600,
        "mrp_paise": 5700,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "SF2607R",
        "expiry_ym": "2028-05",
        "stock": 16,
    },
    {
        "name": "Hansaplast Washproof Bandage",
        "brand": "Beiersdorf",
        "variant": "20 strips",
        "unit": "20 strips box",
        "count_unit": "box",
        "category": "Antiseptics & Wound Care",
        "aliases": ["hansaplast", "bandaid", "bandage", "पट्टी", "బ్యాండేజ్"],
        "price_paise": 4800,
        "mrp_paise": 6000,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "HN2606S",
        "expiry_ym": "2029-01",
        "stock": 30,
    },
    # D. Cold, Cough, Pain Sprays & Devices (7 SKUs)
    {
        "name": "Volini Pain Relief Spray",
        "brand": "Sun Pharma",
        "variant": "62g",
        "unit": "62g can",
        "count_unit": "can",
        "category": "Cold, Sprays & Devices",
        "aliases": ["volini", "वोलिनी", "వోలిని", "pain spray", "spray"],
        "price_paise": 20500,
        "mrp_paise": 25600,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "VL2609T",
        "expiry_ym": "2028-09",
        "stock": 15,
    },
    {
        "name": "Moov Active Spray",
        "brand": "Reckitt",
        "variant": "50g",
        "unit": "50g can",
        "count_unit": "can",
        "category": "Cold, Sprays & Devices",
        "aliases": ["moov", "मूव", "మూవ్", "back pain spray", "pain spray"],
        "price_paise": 18600,
        "mrp_paise": 23300,
        "gst_pct": 5.00,
        "schedule_type": "OTC",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "MV2605U",
        "expiry_ym": "2028-06",
        "stock": 9,
    },
    {
        "name": "Vicks VapoRub",
        "brand": "P&G Health",
        "variant": "50ml",
        "unit": "50ml jar",
        "count_unit": "jar",
        "category": "Cold, Sprays & Devices",
        "aliases": ["vicks", "vaporub", "विक्स", "విక్స్", "balm"],
        "price_paise": 15900,
        "mrp_paise": 19900,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "VV2608V",
        "expiry_ym": "2028-11",
        "stock": 20,
    },
    {
        "name": "Vicks Inhaler",
        "brand": "P&G Health",
        "variant": "0.5ml",
        "unit": "0.5ml unit",
        "count_unit": "unit",
        "category": "Cold, Sprays & Devices",
        "aliases": ["vicks inhaler", "inhaler", "इन्हेलर", "ఇన్హేలర్"],
        "price_paise": 5500,
        "mrp_paise": 6900,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 24,
        "batch_no": "VI2604W",
        "expiry_ym": "2028-10",
        "stock": 35,
    },
    {
        "name": "Vicks Cough Drops",
        "brand": "P&G Health",
        "variant": "Double Power · 25 lozenges",
        "unit": "25 lozenges pack",
        "count_unit": "pack",
        "category": "Cold, Sprays & Devices",
        "aliases": ["vicks drops", "lozenge", "cough drops", "गले की गोली", "దగ్గు బిళ్ళలు"],
        "price_paise": 4000,
        "mrp_paise": 5000,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 20,
        "batch_no": "VC2607X",
        "expiry_ym": "2028-04",
        "stock": 40,
    },
    {
        "name": "Cofsils Ginger Lemon",
        "brand": "Cipla",
        "variant": "10 lozenges",
        "unit": "10 lozenges strip",
        "count_unit": "strip",
        "category": "Cold, Sprays & Devices",
        "aliases": ["cofsils", "cough drops", "throat lozenge", "lozenge"],
        "price_paise": 3100,
        "mrp_paise": 3900,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_K",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 30,
        "batch_no": "CF2606Y",
        "expiry_ym": "2028-03",
        "stock": 18,
    },
    {
        "name": "Dr. Morepen MT-110 Thermometer",
        "brand": "Morepen",
        "variant": "1 digital unit",
        "unit": "1 digital unit",
        "count_unit": "unit",
        "category": "Cold, Sprays & Devices",
        "aliases": ["thermometer", "dr morepen", "mt-110", "थर्मामीटर", "థర్మామీటర్", "fever meter"],
        "price_paise": 12000,
        "mrp_paise": 15000,
        "gst_pct": 5.00,
        "schedule_type": "DEVICE",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 10,
        "batch_no": "MT2601Z",
        "expiry_ym": "2030-01",
        "stock": 8,
    },
    # E. 2026 Compliance Gate Demo + Restricted Schedule H / H1 (5 SKUs)
    {
        "name": "Paracetamol Oral Suspension 100ml",
        "brand": "Demo Generic",
        "variant": "Demo Syrup SKU · G.S.R. 477(E)",
        "unit": "100ml bottle",
        "count_unit": "bottle",
        "category": "Syrups & Rx",
        "aliases": [
            "paracetamol syrup",
            "paracetamol oral suspension",
            "oral suspension",
            "fever syrup",
            "syrup",
            "सिरप",
            "సిరప్",
            "పారాసిటమాల్ సిరప్",
            "पैरासिटामोल सिरप",
        ],
        "price_paise": 4500,
        "mrp_paise": 5600,
        "gst_pct": 5.00,
        "schedule_type": "LICENCED_SYRUP",
        "orderable_by_ai": True,
        "allow_substitution": True,
        "units_per_box": 12,
        "batch_no": "PS2609S",
        "expiry_ym": "2028-04",
        "stock": 18,
    },
    {
        "name": "Amoxicillin 500mg",
        "brand": "Pharma Rx",
        "variant": "10 caps · Schedule H",
        "unit": "10 caps strip",
        "count_unit": "strip",
        "category": "Syrups & Rx",
        "aliases": ["amoxicillin", "amoxycillin", "amox 500", "अमोक्सीसिलिन", "అమాక్సిసిలిన్", "antibiotic", "schedule h"],
        "price_paise": 0,
        "mrp_paise": None,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_H",
        "orderable_by_ai": False,
        "allow_substitution": False,
        "units_per_box": 10,
        "batch_no": "AM2604H",
        "expiry_ym": "2028-02",
        "stock": 24,
    },
    {
        "name": "Pantoprazole 40mg",
        "brand": "Pharma Rx",
        "variant": "10 tabs · Schedule H",
        "unit": "10 tabs strip",
        "count_unit": "strip",
        "category": "Syrups & Rx",
        "aliases": ["pantoprazole", "pan 40", "pantocid", "पैन्टोप्राज़ोल", "పాంటోప్రజోల్", "acidity tablet", "schedule h"],
        "price_paise": 0,
        "mrp_paise": None,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_H",
        "orderable_by_ai": False,
        "allow_substitution": False,
        "units_per_box": 10,
        "batch_no": "PN2605H",
        "expiry_ym": "2028-03",
        "stock": 30,
    },
    {
        "name": "Azithromycin 500mg",
        "brand": "Pharma Rx",
        "variant": "5 tabs · Schedule H Restricted Rx",
        "unit": "5 tabs strip",
        "count_unit": "strip",
        "category": "Syrups & Rx",
        "aliases": ["azithromycin", "azithral", "azee 500", "एज़िथ्रोमाइसिन", "అజిత్రోమైసిన్", "antibiotic", "schedule h"],
        "price_paise": 0,
        "mrp_paise": None,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_H",
        "orderable_by_ai": False,
        "allow_substitution": False,
        "units_per_box": 10,
        "batch_no": "AZ2606H",
        "expiry_ym": "2028-04",
        "stock": 20,
    },
    {
        "name": "Ciprofloxacin 500mg",
        "brand": "Pharma Rx",
        "variant": "10 tabs · Schedule H1 Register",
        "unit": "10 tabs strip",
        "count_unit": "strip",
        "category": "Syrups & Rx",
        "aliases": ["ciprofloxacin", "ciplox 500", "alprazolam", "सिप्रोफ्लोक्सासिन", "సిప్రోఫ్లోక్సాసిన్", "अल्प्राजोलम", "అల్ప్రజోలం", "schedule h1"],
        "price_paise": 0,
        "mrp_paise": None,
        "gst_pct": 5.00,
        "schedule_type": "SCHEDULE_H1",
        "orderable_by_ai": False,
        "allow_substitution": False,
        "units_per_box": 10,
        "batch_no": "CP2607H",
        "expiry_ym": "2028-05",
        "stock": 15,
    },
]

_PHARMA_KEYS: set[tuple[str, str, str]] = {(p["name"], p["variant"], p["unit"]) for p in SEED_PRODUCTS}


async def seed_database(pool: AsyncConnectionPool) -> None:
    """Idempotently seed 3 licensed chemists, archive old kirana SKUs, and upsert 29 B2B Pharma SKUs."""
    async with pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL app.scope = 'dashboard'")

            # Upsert chemists cleanly by phone (preserves existing retailer_id FKs on upgraded volumes)
            for retailer in SEED_RETAILERS:
                await conn.execute(
                    """
                    INSERT INTO retailers (
                        shop_name, contact_name, phone, preferred_lang,
                        drug_license_no, drug_license_status, typical_items_note
                    )
                    VALUES (
                        %(shop_name)s, %(contact_name)s, %(phone)s, %(preferred_lang)s,
                        %(drug_license_no)s, %(drug_license_status)s, %(typical_items_note)s
                    )
                    ON CONFLICT (phone) DO UPDATE SET
                        shop_name = EXCLUDED.shop_name,
                        contact_name = EXCLUDED.contact_name,
                        preferred_lang = COALESCE(NULLIF(retailers.preferred_lang, ''), EXCLUDED.preferred_lang),
                        drug_license_no = EXCLUDED.drug_license_no,
                        drug_license_status = EXCLUDED.drug_license_status,
                        typical_items_note = EXCLUDED.typical_items_note
                    """,
                    retailer,
                )

            # Archive any legacy non-pharma SKUs without deleting historical order_items FKs
            existing_products = await (await conn.execute("SELECT id, name, variant, unit FROM products")).fetchall()
            legacy_ids = [
                int(row["id"])
                for row in existing_products
                if (row["name"], row["variant"], row["unit"]) not in _PHARMA_KEYS
            ]
            if legacy_ids:
                await conn.execute(
                    "UPDATE products SET is_active = FALSE WHERE id = ANY(%s)",
                    (legacy_ids,),
                )

            # Upsert all 29 B2B Pharma SKUs
            for product in SEED_PRODUCTS:
                await conn.execute(
                    """
                    INSERT INTO products (
                        name, brand, variant, unit, count_unit, category, aliases,
                        price_paise, mrp_paise, gst_pct, schedule_type,
                        orderable_by_ai, allow_substitution, units_per_box,
                        batch_no, expiry_ym, stock, is_active
                    )
                    VALUES (
                        %(name)s, %(brand)s, %(variant)s, %(unit)s, %(count_unit)s, %(category)s, %(aliases)s,
                        %(price_paise)s, %(mrp_paise)s, %(gst_pct)s, %(schedule_type)s,
                        %(orderable_by_ai)s, %(allow_substitution)s, %(units_per_box)s,
                        %(batch_no)s, %(expiry_ym)s, %(stock)s, TRUE
                    )
                    ON CONFLICT (name, variant, unit) DO UPDATE SET
                        brand = EXCLUDED.brand,
                        count_unit = EXCLUDED.count_unit,
                        category = EXCLUDED.category,
                        aliases = EXCLUDED.aliases,
                        mrp_paise = EXCLUDED.mrp_paise,
                        gst_pct = EXCLUDED.gst_pct,
                        schedule_type = EXCLUDED.schedule_type,
                        orderable_by_ai = EXCLUDED.orderable_by_ai,
                        allow_substitution = EXCLUDED.allow_substitution,
                        units_per_box = EXCLUDED.units_per_box,
                        batch_no = EXCLUDED.batch_no,
                        expiry_ym = EXCLUDED.expiry_ym,
                        price_paise = EXCLUDED.price_paise,
                        is_active = TRUE
                    """,
                    product,
                )

            # Seed one historical demo order on completely fresh databases so KPI cards aren't blank
            any_orders = await (await conn.execute("SELECT COUNT(*) AS cnt FROM orders")).fetchone()
            if int(any_orders["cnt"]) == 0:
                first_retailer = await (
                    await conn.execute("SELECT id FROM retailers WHERE phone = '+919848011111'")
                ).fetchone()
                dolo = await (
                    await conn.execute("SELECT id, name, variant, unit, price_paise FROM products WHERE name = 'Dolo 650' LIMIT 1")
                ).fetchone()
                electral = await (
                    await conn.execute("SELECT id, name, variant, unit, price_paise FROM products WHERE name = 'Electral ORS Powder' LIMIT 1")
                ).fetchone()
                if first_retailer and dolo and electral:
                    hist_call_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
                    await conn.execute(
                        """
                        INSERT INTO call_sessions (id, direction, retailer_id, caller_phone, language, status, transcript_json, started_at, ended_at)
                        VALUES (%s, 'web', %s, '+919848011111', 'te-IN', 'completed', '[]'::jsonb, NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days')
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (hist_call_id, int(first_retailer["id"])),
                    )
                    total = 10 * int(dolo["price_paise"]) + 10 * int(electral["price_paise"])
                    order_row = await (
                        await conn.execute(
                            """
                            INSERT INTO orders (call_id, retailer_id, status, subtotal_paise, total_paise, idempotency_key, confirmed_at)
                            VALUES (%s, %s, 'confirmed', %s, %s, 'seed-historical-pharma-1', NOW() - INTERVAL '2 days')
                            ON CONFLICT (idempotency_key) DO NOTHING
                            RETURNING id
                            """,
                            (hist_call_id, int(first_retailer["id"]), total, total),
                        )
                    ).fetchone()
                    if order_row:
                        oid = int(order_row["id"])
                        for prod, qty in ((dolo, 10), (electral, 10)):
                            await conn.execute(
                                """
                                INSERT INTO order_items (order_id, call_id, product_id, product_label, quantity, unit_price_paise)
                                VALUES (%s, %s, %s, %s, %s, %s)
                                ON CONFLICT (order_id, product_id) DO NOTHING
                                """,
                                (
                                    oid,
                                    hist_call_id,
                                    int(prod["id"]),
                                    f"{prod['name']} ({prod['variant']}, {prod['unit']})",
                                    qty,
                                    int(prod["price_paise"]),
                                ),
                            )
    invalidate_stt_keyterms_cache()


_KEYTERMS_CACHE_TTL_S = 60.0
_keyterms_cache: dict[tuple[int, int], tuple[float, list[str]]] = {}


def invalidate_stt_keyterms_cache() -> None:
    """Clear the cached STT keyterm list when the product catalog changes."""
    _keyterms_cache.clear()


async def get_stt_keyterms(pool: AsyncConnectionPool | None = None, limit: int = 50) -> list[str]:
    """High-value round-robin pharma brand, molecule, and unit terms passed to Sarvam saaras:v4 keyterms."""
    base_terms = [
        "Dolo 650",
        "Crocin Advance",
        "Paracip",
        "Paracetamol",
        "Saridon",
        "Disprin",
        "Electral",
        "ORS",
        "Electrokind",
        "Glucon-D",
        "Dettol",
        "Savlon",
        "Betadine",
        "Soframycin",
        "Hansaplast",
        "Volini",
        "Moov",
        "Vicks",
        "Cofsils",
        "Morepen",
        "Amoxicillin",
        "Pantoprazole",
        "Azithromycin",
        "Ciprofloxacin",
        "Alprazolam",
        "strip",
        "sachet",
        "bottle",
        "pharmacist",
    ]
    if pool is None:
        return base_terms[:limit]

    cache_key = (id(pool), limit)
    now_mono = time.monotonic()
    cached = _keyterms_cache.get(cache_key)
    if cached and now_mono < cached[0]:
        return list(cached[1])

    try:
        async with pool.connection() as conn:
            rows = await (
                await conn.execute(
                    "SELECT name, brand FROM products WHERE is_active = TRUE ORDER BY id"
                )
            ).fetchall()
    except Exception:
        return base_terms[:limit]

    terms: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip()
        low = cleaned.lower()
        if cleaned and low not in seen and len(terms) < limit:
            seen.add(low)
            terms.append(cleaned)

    # Round-robin: SKU names first so every medicine gets represented within 50 slots, then brands & trade units
    for row in rows:
        _add(row["name"])
    for row in rows:
        _add(row["brand"])
    for extra in base_terms:
        _add(extra)
    out = terms[:limit]
    _keyterms_cache[cache_key] = (now_mono + _KEYTERMS_CACHE_TTL_S, list(out))
    return out
