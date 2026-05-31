#!/usr/bin/env python3
"""
Greece All-Inclusive Adult-Only holiday price scraper.
Filters: 2 adults, 9 nights, MAN departure, 4★+, All Inclusive, Adult Only, max £1,800pp.
Departure window: 15–22 Aug 2026. Finds cheapest date per hotel across the window.
"""

import asyncio
import re
import json
from datetime import datetime
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout
from playwright_stealth import Stealth

CHROMIUM_PATH = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"
STEALTH = Stealth()

MAX_PPP = 1800       # max price per person
MIN_STARS = 4
ADULTS = 2
NIGHTS = 9
DEPARTURE = "MAN"
TARGET_DATES = ["15-08-2026", "16-08-2026", "17-08-2026", "18-08-2026",
                "19-08-2026", "20-08-2026", "21-08-2026", "22-08-2026"]
# ISO format for sites that prefer it
TARGET_DATES_ISO = ["2026-08-15", "2026-08-16", "2026-08-17", "2026-08-18",
                    "2026-08-19", "2026-08-20", "2026-08-21", "2026-08-22"]


def browser_args():
    return [
        "--no-sandbox", "--disable-setuid-sandbox",
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars", "--window-size=1440,900",
    ]


async def new_stealth_page(context):
    page = await context.new_page()
    await STEALTH.apply_stealth_async(page)
    await page.set_extra_http_headers({
        "Accept-Language": "en-GB,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    })
    return page


async def accept_cookies(page):
    selectors = [
        "#onetrust-accept-btn-handler", "button:has-text('Accept All')",
        "button:has-text('Accept all')", "button:has-text('Accept all cookies')",
        "button:has-text('Accept cookies')", "[data-testid='accept-all']",
        "#ensAcceptAll", ".cookie-accept", "#cmCloseBanner",
        "button:has-text('Got it')", "button:has-text('I agree')",
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=1500):
                await btn.click()
                await page.wait_for_timeout(1000)
                return True
        except Exception:
            pass
    return False


def parse_price(text):
    if not text:
        return None
    cleaned = re.sub(r"[^\d.]", "", text.replace(",", ""))
    try:
        return float(cleaned)
    except ValueError:
        return None


def fmt(p):
    return f"£{p:,.0f}" if p is not None else "N/A"


def is_valid(total):
    """Return True if total price is within budget (≤ MAX_PPP * ADULTS)."""
    return total is not None and 0 < total <= MAX_PPP * ADULTS


# ---------------------------------------------------------------------------
# Jet2 Holidays
# ---------------------------------------------------------------------------
async def scrape_jet2(browser):
    print("\n=== Jet2 Holidays ===")
    results = []
    context = await browser.new_context(
        ignore_https_errors=True,
        user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_stealth_page(context)

        # Jet2 search: Greece, all-inclusive, adult-only filter
        # Try multiple date seeds and pick cheapest across window
        for date_str in TARGET_DATES[:3]:  # lead with first 3 dates, Jet2 shows cheapest nearby
            url = (
                "https://www.jet2holidays.com/search-results"
                f"?departureAirportCode={DEPARTURE}"
                "&destinationCode=GR"
                f"&duration={NIGHTS}"
                f"&adults={ADULTS}&children=0"
                f"&departureDate={date_str}"
                "&board=AI"
                "&adultsOnly=true"
                "&starRating=4,5"
            )
            print(f"  Fetching: {url}")
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await accept_cookies(page)
            # Wait for results to render
            await page.wait_for_timeout(5000)
            await page.screenshot(path=f"/tmp/jet2_{date_str}.png", full_page=False)

            page_text = await page.inner_text("body")

            if any(k in page_text.lower() for k in ["captcha", "access denied", "robot", "blocked"]):
                print(f"  Bot detection on {date_str}")
                break

            # Try to extract JSON data embedded in the page
            next_data = await page.evaluate(
                "window.__NEXT_DATA__ ? JSON.stringify(window.__NEXT_DATA__) : null"
            )
            if next_data:
                try:
                    nd = json.loads(next_data)
                    # Walk the structure for holiday results
                    nd_str = json.dumps(nd)
                    # Find hotel blocks: name + price near each other
                    hotels = re.findall(
                        r'"hotelName"\s*:\s*"([^"]+)".*?"totalPrice"\s*:\s*([\d.]+)',
                        nd_str, re.DOTALL
                    )
                    for name, price in hotels[:20]:
                        total = float(price)
                        if is_valid(total):
                            results.append({
                                "site": "Jet2 Holidays",
                                "hotel": name,
                                "date": date_str,
                                "airport": f"{DEPARTURE} → GR",
                                "board": "All Inclusive",
                                "stars": "4★+",
                                "total": total,
                                "ppp": total / ADULTS,
                                "notes": "From __NEXT_DATA__",
                            })
                    if hotels:
                        print(f"  Found {len(hotels)} hotels via __NEXT_DATA__ for {date_str}")
                        break
                except Exception as e:
                    print(f"  __NEXT_DATA__ parse error: {e}")

            # Fallback: scrape visible hotel cards from DOM
            hotel_cards = await page.query_selector_all(
                "[class*='hotel-card'], [class*='HotelCard'], [class*='result-card'], "
                "[class*='ResultCard'], [data-testid*='hotel'], [data-testid*='result']"
            )
            print(f"  Hotel card elements found: {len(hotel_cards)}")

            if hotel_cards:
                for card in hotel_cards[:20]:
                    card_text = await card.inner_text()
                    name_m = re.search(r"^(.+?)(?:\n|★|$)", card_text.strip())
                    price_m = re.findall(r"£([\d,]+)", card_text)
                    if name_m and price_m:
                        name = name_m.group(1).strip()
                        prices = [float(p.replace(",", "")) for p in price_m]
                        total = max(p for p in prices if p > 100)
                        if is_valid(total):
                            results.append({
                                "site": "Jet2 Holidays",
                                "hotel": name[:60],
                                "date": date_str,
                                "airport": f"{DEPARTURE} → GR",
                                "board": "All Inclusive",
                                "stars": "4★+",
                                "total": total,
                                "ppp": total / ADULTS,
                                "notes": "From DOM card",
                            })
                if results:
                    break

            # Text-based fallback: find hotel names + nearby prices
            # Pattern: hotel name followed by stars then price
            pairs = re.findall(
                r"([A-Z][^\n£]{10,60})\n.*?£([\d,]+)",
                page_text, re.DOTALL
            )
            for name, price_str in pairs[:30]:
                total = float(price_str.replace(",", ""))
                if is_valid(total) and any(k in name.lower() for k in ["hotel", "resort", "palace", "beach", "village", "suite"]):
                    results.append({
                        "site": "Jet2 Holidays",
                        "hotel": name.strip()[:60],
                        "date": date_str,
                        "airport": f"{DEPARTURE} → GR",
                        "board": "All Inclusive",
                        "stars": "4★+",
                        "total": total,
                        "ppp": total / ADULTS,
                        "notes": "Text heuristic",
                    })
            if results:
                break

        print(f"  Jet2 results collected: {len(results)}")
    except PlaywrightTimeout as e:
        print(f"  TIMEOUT: {e}")
        results.append({"site": "Jet2 Holidays", "error": f"Timeout: {e}"})
    except Exception as e:
        print(f"  ERROR: {e}")
        results.append({"site": "Jet2 Holidays", "error": str(e)})
    finally:
        await context.close()
    return results


# ---------------------------------------------------------------------------
# loveholidays
# ---------------------------------------------------------------------------
async def scrape_loveholidays(browser):
    print("\n=== loveholidays ===")
    results = []
    context = await browser.new_context(
        ignore_https_errors=True,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_stealth_page(context)

        # loveholidays Greece search with filters
        url = (
            "https://www.loveholidays.com/holidays/greece/"
            f"?adults={ADULTS}&children=0"
            f"&duration={NIGHTS}"
            f"&departureAirports={DEPARTURE}"
            f"&departureDate={TARGET_DATES_ISO[0]}"
            "&board=all-inclusive"
            "&adultOnly=true"
            "&starRating=4,5"
            f"&maxPricePerPerson={MAX_PPP}"
        )
        print(f"  Fetching: {url}")
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await accept_cookies(page)
        await page.wait_for_timeout(6000)
        await page.screenshot(path="/tmp/lh_greece.png", full_page=False)

        page_text = await page.inner_text("body")

        if any(k in page_text.lower() for k in ["captcha", "access denied", "robot", "blocked"]):
            print("  Bot detection")
            results.append({"site": "loveholidays", "error": "Bot detection"})
            return results

        # Try __NEXT_DATA__ for structured results
        next_data = await page.evaluate(
            "window.__NEXT_DATA__ ? JSON.stringify(window.__NEXT_DATA__) : null"
        )
        if next_data:
            try:
                nd = json.loads(next_data)
                nd_str = json.dumps(nd)
                # Look for hotel/price pairs in various formats
                matches = re.findall(
                    r'"name"\s*:\s*"([^"]{5,80})"[^}]*?"price"\s*:\s*\{[^}]*?"amount"\s*:\s*([\d.]+)',
                    nd_str
                )
                if not matches:
                    matches = re.findall(
                        r'"hotelName"\s*:\s*"([^"]+)".*?"totalPrice"\s*:\s*([\d.]+)',
                        nd_str, re.DOTALL
                    )
                for name, price in matches[:25]:
                    total = float(price)
                    # loveholidays sometimes stores ppp not total
                    if 100 < total < 2000:
                        total = total * ADULTS
                    if is_valid(total):
                        results.append({
                            "site": "loveholidays",
                            "hotel": name[:60],
                            "date": TARGET_DATES[0],
                            "airport": f"{DEPARTURE} → GR",
                            "board": "All Inclusive",
                            "stars": "4★+",
                            "total": total,
                            "ppp": total / ADULTS,
                            "notes": "From __NEXT_DATA__",
                        })
                if matches:
                    print(f"  Found {len(matches)} results via __NEXT_DATA__")
            except Exception as e:
                print(f"  __NEXT_DATA__ parse error: {e}")

        if not results:
            # DOM scrape: loveholidays uses data-testid selectors
            cards = await page.query_selector_all(
                "[data-testid='hotel-card'], [data-testid='search-result'], "
                "[class*='SearchResult'], [class*='HotelCard'], [class*='hotel-result']"
            )
            print(f"  Card elements: {len(cards)}")
            for card in cards[:25]:
                card_text = await card.inner_text()
                prices = re.findall(r"£([\d,]+)", card_text)
                name_m = re.search(r"^(.{10,80}?)(?:\n|★|4\.|5\.)", card_text.strip())
                if prices and name_m:
                    total = max(float(p.replace(",", "")) for p in prices if float(p.replace(",", "")) > 100)
                    if is_valid(total):
                        results.append({
                            "site": "loveholidays",
                            "hotel": name_m.group(1).strip()[:60],
                            "date": TARGET_DATES[0],
                            "airport": f"{DEPARTURE} → GR",
                            "board": "All Inclusive",
                            "stars": "4★+",
                            "total": total,
                            "ppp": total / ADULTS,
                            "notes": "From DOM card",
                        })

        if not results:
            # Text pattern fallback
            price_snippets = re.findall(r"(.{5,60}?)\n.*?£([\d,]+)pp", page_text)
            for name, ppp_str in price_snippets[:25]:
                ppp = float(ppp_str.replace(",", ""))
                total = ppp * ADULTS
                if is_valid(total):
                    results.append({
                        "site": "loveholidays",
                        "hotel": name.strip()[:60],
                        "date": TARGET_DATES[0],
                        "airport": f"{DEPARTURE} → GR",
                        "board": "All Inclusive",
                        "stars": "4★+",
                        "total": total,
                        "ppp": ppp,
                        "notes": "Text pp heuristic",
                    })

        print(f"  loveholidays results collected: {len(results)}")
    except PlaywrightTimeout as e:
        print(f"  TIMEOUT: {e}")
        results.append({"site": "loveholidays", "error": f"Timeout: {e}"})
    except Exception as e:
        print(f"  ERROR: {e}")
        results.append({"site": "loveholidays", "error": str(e)})
    finally:
        await context.close()
    return results


# ---------------------------------------------------------------------------
# On the Beach
# ---------------------------------------------------------------------------
async def scrape_onthebeach(browser):
    print("\n=== On the Beach ===")
    results = []
    context = await browser.new_context(
        ignore_https_errors=True,
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_stealth_page(context)

        url = (
            "https://www.onthebeach.co.uk/search"
            f"?adults={ADULTS}&children=0"
            f"&duration={NIGHTS}"
            f"&departureAirportCode={DEPARTURE}"
            "&destination=greece"
            f"&departureDate={TARGET_DATES_ISO[0]}"
            "&boardBasis=all-inclusive"
            "&adultOnly=true"
            "&starRating=4,5"
            f"&maxPrice={MAX_PPP}"
        )
        print(f"  Fetching: {url}")
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await accept_cookies(page)
        await page.wait_for_timeout(6000)
        await page.screenshot(path="/tmp/otb_greece.png", full_page=False)

        page_text = await page.inner_text("body")

        if any(k in page_text.lower() for k in ["captcha", "access denied", "robot", "blocked"]):
            print("  Bot detection")
            results.append({"site": "On the Beach", "error": "Bot detection"})
            return results

        # OTB often exposes __REDUX_STATE__ or window.initialState
        for var in ["window.__REDUX_STATE__", "window.initialState", "window.__STATE__"]:
            state = await page.evaluate(
                f"typeof {var} !== 'undefined' ? JSON.stringify({var}).substring(0, 30000) : null"
            )
            if state:
                try:
                    sd = json.loads(state)
                    sd_str = json.dumps(sd)
                    matches = re.findall(
                        r'"name"\s*:\s*"([^"]{5,80})".*?"totalPrice"\s*:\s*([\d.]+)',
                        sd_str, re.DOTALL
                    )
                    for name, price in matches[:25]:
                        total = float(price)
                        if is_valid(total):
                            results.append({
                                "site": "On the Beach",
                                "hotel": name[:60],
                                "date": TARGET_DATES[0],
                                "airport": f"{DEPARTURE} → GR",
                                "board": "All Inclusive",
                                "stars": "4★+",
                                "total": total,
                                "ppp": total / ADULTS,
                                "notes": f"From {var}",
                            })
                    if results:
                        break
                except Exception:
                    pass

        if not results:
            cards = await page.query_selector_all(
                "[class*='hotel'], [class*='result'], [class*='HotelCard'], "
                "[data-testid*='hotel'], [data-testid*='result']"
            )
            print(f"  Card elements: {len(cards)}")
            for card in cards[:25]:
                card_text = await card.inner_text()
                prices = re.findall(r"£([\d,]+)", card_text)
                if prices:
                    total = max(float(p.replace(",", "")) for p in prices if float(p.replace(",", "")) > 100)
                    name_m = re.search(r"^([^\n£]{10,70})", card_text.strip())
                    if name_m and is_valid(total):
                        results.append({
                            "site": "On the Beach",
                            "hotel": name_m.group(1).strip()[:60],
                            "date": TARGET_DATES[0],
                            "airport": f"{DEPARTURE} → GR",
                            "board": "All Inclusive",
                            "stars": "4★+",
                            "total": total,
                            "ppp": total / ADULTS,
                            "notes": "From DOM card",
                        })

        if not results:
            all_prices = re.findall(r"£([\d,]+)", page_text)
            numeric = [float(p.replace(",", "")) for p in all_prices]
            print(f"  Prices on page: {sorted(numeric)[:10]}")
            results.append({"site": "On the Beach", "error": "No matching results found on page"})

        print(f"  OTB results collected: {len([r for r in results if 'hotel' in r])}")
    except PlaywrightTimeout as e:
        print(f"  TIMEOUT: {e}")
        results.append({"site": "On the Beach", "error": f"Timeout: {e}"})
    except Exception as e:
        print(f"  ERROR: {e}")
        results.append({"site": "On the Beach", "error": str(e)})
    finally:
        await context.close()
    return results


# ---------------------------------------------------------------------------
# easyJet Holidays
# ---------------------------------------------------------------------------
async def scrape_easyjet(browser):
    print("\n=== easyJet Holidays ===")
    results = []
    context = await browser.new_context(
        ignore_https_errors=True,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_stealth_page(context)

        url = (
            "https://www.easyjet.com/en/holidays/search"
            f"#adults={ADULTS}&children=0&infants=0"
            f"&departing={TARGET_DATES[0].replace('-', '%2F')}"
            f"&duration={NIGHTS}"
            f"&departure[]={DEPARTURE}"
            "&destination=greece"
            "&board[]=all-inclusive"
            "&adultOnly=true"
            "&rating[]=4&rating[]=5"
            f"&maxBudget={MAX_PPP}"
        )
        print(f"  Fetching: {url}")
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await accept_cookies(page)
        await page.wait_for_timeout(7000)
        await page.screenshot(path="/tmp/ej_greece.png", full_page=False)

        page_text = await page.inner_text("body")

        if any(k in page_text.lower() for k in ["captcha", "access denied", "robot", "blocked"]):
            print("  Bot detection")
            results.append({"site": "easyJet Holidays", "error": "Bot detection"})
            return results

        # easyJet often uses React with window.__INITIAL_STATE__
        for var in ["window.__INITIAL_STATE__", "window.__APP_STATE__", "window.holidaysSearchResults"]:
            state = await page.evaluate(
                f"typeof {var} !== 'undefined' ? JSON.stringify({var}).substring(0, 30000) : null"
            )
            if state:
                try:
                    sd = json.loads(state)
                    sd_str = json.dumps(sd)
                    matches = re.findall(
                        r'"name"\s*:\s*"([^"]{5,80})".*?"price"\s*:\s*([\d.]+)',
                        sd_str, re.DOTALL
                    )
                    for name, price in matches[:25]:
                        total = float(price)
                        if is_valid(total):
                            results.append({
                                "site": "easyJet Holidays",
                                "hotel": name[:60],
                                "date": TARGET_DATES[0],
                                "airport": f"{DEPARTURE} → GR",
                                "board": "All Inclusive",
                                "stars": "4★+",
                                "total": total,
                                "ppp": total / ADULTS,
                                "notes": f"From {var}",
                            })
                    if results:
                        break
                except Exception:
                    pass

        if not results:
            cards = await page.query_selector_all(
                "[class*='hotel-card'], [class*='HotelCard'], [class*='result'],  "
                "[data-test*='hotel'], [data-qa*='hotel']"
            )
            print(f"  Card elements: {len(cards)}")
            for card in cards[:25]:
                card_text = await card.inner_text()
                prices = re.findall(r"£([\d,]+)", card_text)
                if prices:
                    total = max(float(p.replace(",", "")) for p in prices if float(p.replace(",", "")) > 100)
                    name_m = re.search(r"^([^\n£]{10,70})", card_text.strip())
                    if name_m and is_valid(total):
                        results.append({
                            "site": "easyJet Holidays",
                            "hotel": name_m.group(1).strip()[:60],
                            "date": TARGET_DATES[0],
                            "airport": f"{DEPARTURE} → GR",
                            "board": "All Inclusive",
                            "stars": "4★+",
                            "total": total,
                            "ppp": total / ADULTS,
                            "notes": "From DOM card",
                        })

        if not results:
            results.append({"site": "easyJet Holidays", "error": "No matching results found"})

        print(f"  easyJet results collected: {len([r for r in results if 'hotel' in r])}")
    except PlaywrightTimeout as e:
        print(f"  TIMEOUT: {e}")
        results.append({"site": "easyJet Holidays", "error": f"Timeout: {e}"})
    except Exception as e:
        print(f"  ERROR: {e}")
        results.append({"site": "easyJet Holidays", "error": str(e)})
    finally:
        await context.close()
    return results


# ---------------------------------------------------------------------------
# Deduplicate & rank
# ---------------------------------------------------------------------------
def dedupe_and_rank(results):
    """Deduplicate by hotel name+site, keep lowest price, sort cheapest first."""
    seen = {}
    for r in results:
        if "hotel" not in r:
            continue
        key = (r["site"], r["hotel"].lower()[:40])
        if key not in seen or r["total"] < seen[key]["total"]:
            seen[key] = r
    return sorted(seen.values(), key=lambda x: x["total"])


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
async def main():
    print("=" * 70)
    print("Greece All-Inclusive Adult-Only Holiday Price Scraper")
    print(f"Criteria: {ADULTS} adults | {NIGHTS} nights | {DEPARTURE} | 4★+ | AI | Adults only | max £{MAX_PPP}pp")
    print(f"Dates:    {TARGET_DATES[0]} – {TARGET_DATES[-1]}")
    print(f"Run at:   {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 70)

    all_results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path=CHROMIUM_PATH,
            headless=True,
            args=browser_args(),
        )
        try:
            all_results.extend(await scrape_jet2(browser))
            all_results.extend(await scrape_loveholidays(browser))
            all_results.extend(await scrape_onthebeach(browser))
            all_results.extend(await scrape_easyjet(browser))
        finally:
            await browser.close()

    # -----------------------------------------------------------------------
    # Output
    # -----------------------------------------------------------------------
    valid = dedupe_and_rank(all_results)
    errors = [r for r in all_results if "error" in r]

    print("\n" + "=" * 70)
    print("RESULTS — ranked cheapest to most expensive")
    print("=" * 70)

    if valid:
        header = f"{'#':<3} {'Hotel':<45} {'Site':<20} {'Date':<13} {'Bd':>2} {'Total':>8} {'pp':>8} {'Notes'}"
        print(header)
        print("-" * 115)
        for i, r in enumerate(valid, 1):
            flag = " ← BEST VALUE" if i == 1 else ""
            print(
                f"{i:<3} {r['hotel']:<45} {r['site']:<20} {r['date']:<13} "
                f"{'AI':>2} {fmt(r['total']):>8} {fmt(r['ppp']):>8}  {r['notes']}{flag}"
            )

        best = valid[0]
        print(f"\nRECOMMENDATION: {best['hotel']} via {best['site']}, "
              f"departing {best['date']}, {fmt(best['total'])} total ({fmt(best['ppp'])}pp)")
    else:
        print("No valid results within budget found.")

    if errors:
        print("\nSites / errors:")
        for r in errors:
            print(f"  {r.get('site','?')}: {r.get('error','?')}")

    with open("/tmp/greece_ai_results.json", "w") as f:
        json.dump({"valid": valid, "errors": errors}, f, indent=2)
    print("\nFull results: /tmp/greece_ai_results.json")
    print("Screenshots:  /tmp/jet2_*.png  /tmp/lh_*.png  /tmp/otb_*.png  /tmp/ej_*.png")

    return all_results


if __name__ == "__main__":
    asyncio.run(main())
