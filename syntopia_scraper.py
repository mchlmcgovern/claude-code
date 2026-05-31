#!/usr/bin/env python3
"""
Syntopia Crete package holiday price scraper.
Searches Jet2, loveholidays, On the Beach, and easyJet Holidays.
"""

import asyncio
import re
import json
from datetime import datetime
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout
from playwright_stealth import Stealth

STEALTH = Stealth()

CHROMIUM_PATH = "/opt/pw-browsers/chromium-1194/chrome-linux/chrome"

TARGET_DATES = [
    "2026-08-15", "2026-08-16", "2026-08-17", "2026-08-18",
    "2026-08-19", "2026-08-20", "2026-08-21", "2026-08-22",
]

RESULTS = []


def make_browser_args():
    return [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars",
        "--window-size=1366,768",
    ]


async def new_page(context):
    page = await context.new_page()
    await STEALTH.apply_stealth_async(page)
    await page.set_extra_http_headers({
        "Accept-Language": "en-GB,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    })
    return page


def parse_price(text):
    """Extract numeric price from a string like '£1,234' or '1234.56'."""
    if not text:
        return None
    m = re.search(r"[\d,]+(?:\.\d{1,2})?", text.replace(",", ""))
    return float(m.group().replace(",", "")) if m else None


def fmt_price(p):
    return f"£{p:,.0f}" if p else "N/A"


# ---------------------------------------------------------------------------
# Jet2 Holidays
# ---------------------------------------------------------------------------
async def scrape_jet2(browser):
    print("\n--- Jet2 Holidays ---")
    results = []
    url = "https://www.jet2holidays.com/greece/crete-heraklion-area/adelianos-kampos-heraklion/the-syntopia"
    context = await browser.new_context(ignore_https_errors=True, 
        user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
        viewport={"width": 1366, "height": 768},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_page(context)
        print(f"  Loading: {url}")
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)

        # Accept cookies if present
        for sel in ["#onetrust-accept-btn-handler", "[data-testid='accept-cookies']",
                    "button:has-text('Accept All')", "button:has-text('Accept all')",
                    "button:has-text('Accept cookies')", ".cookie-accept"]:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    print("  Accepted cookies")
                    await page.wait_for_timeout(1500)
                    break
            except Exception:
                pass

        # Take screenshot for debugging
        await page.screenshot(path="/tmp/jet2_loaded.png", full_page=False)

        # Look for departure date selector / search form
        # Jet2 hotel pages show a search panel - fill in criteria
        await page.wait_for_timeout(2000)

        # Try to find departure airport field
        departure_selectors = [
            "input[placeholder*='airport']", "input[placeholder*='Airport']",
            "[data-testid*='departure']", ".departure-airport input",
            "select[name*='airport']", "#departureAirport",
        ]
        for sel in departure_selectors:
            try:
                el = page.locator(sel).first
                if await el.is_visible(timeout=1500):
                    print(f"  Found departure field: {sel}")
                    break
            except Exception:
                pass

        # Check page content for pricing info
        content = await page.content()

        # Look for any price indicators on the page
        price_patterns = [
            r"£[\d,]+(?:\.\d{2})?",
            r"from\s+£[\d,]+",
            r"[\d,]+pp",
        ]
        prices_found = []
        for pat in price_patterns:
            matches = re.findall(pat, content)
            prices_found.extend(matches[:5])

        if prices_found:
            print(f"  Price snippets found on page: {prices_found[:5]}")

        # Try to interact with search/availability panel
        # Jet2 typically has a "Check Availability" or date picker
        check_avail_selectors = [
            "button:has-text('Check availability')",
            "button:has-text('Search')",
            "button:has-text('View deals')",
            ".search-button", "#searchButton",
            "[data-testid='search-button']",
        ]
        clicked_search = False
        for sel in check_avail_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=1500):
                    print(f"  Clicking: {sel}")
                    await btn.click()
                    await page.wait_for_timeout(3000)
                    clicked_search = True
                    break
            except Exception:
                pass

        # Look for a search/filter form with date options
        # Try scrolling to find pricing calendar or date grid
        await page.evaluate("window.scrollTo(0, 500)")
        await page.wait_for_timeout(1000)

        page_text = await page.inner_text("body")

        # Extract structured price data from page
        date_price_re = re.compile(
            r"(\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4})"
            r".*?£([\d,]+)",
            re.DOTALL | re.IGNORECASE
        )
        date_price_matches = date_price_re.findall(page_text)
        if date_price_matches:
            print(f"  Found {len(date_price_matches)} date/price pairs")

        # Attempt a direct search URL approach for Jet2
        # Jet2 search URL format
        search_url = (
            "https://www.jet2holidays.com/search-results"
            "?departureAirportCode=MAN"
            "&destinationCode=HER"
            "&duration=9"
            "&adults=2"
            "&children=0"
            "&departureDate=15-08-2026"
            "&board=AI"
        )
        print(f"  Trying search URL: {search_url}")
        await page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)
        await page.screenshot(path="/tmp/jet2_search.png", full_page=False)

        content2 = await page.content()
        page_text2 = await page.inner_text("body")

        # Look for Syntopia in results
        syntopia_idx = page_text2.lower().find("syntopia")
        if syntopia_idx >= 0:
            snippet = page_text2[max(0, syntopia_idx-50):syntopia_idx+300]
            print(f"  Found 'Syntopia' snippet:\n    {snippet[:250]}")
            prices_near = re.findall(r"£[\d,]+(?:\.\d{2})?", snippet)
            if prices_near:
                total = parse_price(prices_near[0])
                results.append({
                    "site": "Jet2 Holidays",
                    "date": "15 Aug 2026",
                    "airport": "MAN → HER",
                    "board": "All Inclusive",
                    "total": total,
                    "ppp": total / 2 if total else None,
                    "notes": "From search results page",
                })
        else:
            print("  Syntopia not found in search results - capturing page prices")
            all_prices = re.findall(r"£([\d,]+)", page_text2)
            print(f"  All prices on page: {all_prices[:10]}")

        # Try individual date URLs
        for date_str in ["15-08-2026", "16-08-2026", "17-08-2026", "18-08-2026"]:
            hotel_url = (
                f"https://www.jet2holidays.com/greece/crete-heraklion-area/"
                f"adelianos-kampos-heraklion/the-syntopia"
                f"?departureAirportCode=MAN&duration=9&adults=2&children=0"
                f"&departureDate={date_str}&board=AI"
            )
            await page.goto(hotel_url, wait_until="domcontentloaded", timeout=60000)
            await page.wait_for_timeout(3000)
            pt = await page.inner_text("body")
            prices_on_page = re.findall(r"£([\d,]+)", pt)
            if prices_on_page:
                # Look for per person prices (usually 3-4 digits) and total (4-5 digits)
                numeric_prices = sorted([int(p.replace(",", "")) for p in prices_on_page
                                         if 200 < int(p.replace(",", "")) < 10000])
                if numeric_prices:
                    print(f"  Date {date_str}: prices found = {numeric_prices[:5]}")
                    # Heuristic: largest reasonable price is total for 2
                    candidate = max([p for p in numeric_prices if p < 8000], default=None)
                    if candidate and not any(r.get("date_raw") == date_str for r in results):
                        results.append({
                            "site": "Jet2 Holidays",
                            "date_raw": date_str,
                            "date": date_str.replace("-", " "),
                            "airport": "MAN → HER",
                            "board": "All Inclusive",
                            "total": float(candidate),
                            "ppp": float(candidate) / 2,
                            "notes": "From hotel page (heuristic price)",
                        })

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
    print("\n--- loveholidays ---")
    results = []
    base_url = "https://www.loveholidays.com/holidays/crete/adelianos-kampos/the-syntopia.html"
    context = await browser.new_context(ignore_https_errors=True, 
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_page(context)
        print(f"  Loading: {base_url}")
        await page.goto(base_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)

        # Accept cookies
        for sel in ["#cmCloseBanner", "button:has-text('Accept')", "button:has-text('Accept all')",
                    "[data-testid='accept-all']", ".cmp-button__accept", "#onetrust-accept-btn-handler"]:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    print(f"  Accepted cookies via {sel}")
                    await page.wait_for_timeout(1500)
                    break
            except Exception:
                pass

        await page.screenshot(path="/tmp/lh_loaded.png", full_page=False)

        # Try search URL with parameters
        search_url = (
            "https://www.loveholidays.com/holidays/crete/adelianos-kampos/the-syntopia.html"
            "?adults=2&children=0&duration=9&departureAirports=MAN"
            "&departureDate=2026-08-15&board=all-inclusive"
        )
        print(f"  Trying parameterised URL: {search_url}")
        await page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)

        await page.screenshot(path="/tmp/lh_search.png", full_page=False)
        page_text = await page.inner_text("body")

        # Look for prices
        prices = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text)
        numeric = [float(p.replace(",", "")) for p in prices if 200 < float(p.replace(",", "")) < 20000]
        numeric_sorted = sorted(numeric)
        print(f"  Prices found: {numeric_sorted[:10]}")

        # Check for CAPTCHA / block
        if any(kw in page_text.lower() for kw in ["captcha", "robot", "blocked", "cloudflare", "access denied"]):
            print("  CAPTCHA/block detected")
            results.append({"site": "loveholidays", "error": "Bot detection / CAPTCHA"})
        elif numeric_sorted:
            # Heuristic: two-person total is likely the largest sub-8000 price
            candidate_totals = [p for p in numeric_sorted if 800 < p < 8000]
            if candidate_totals:
                total = candidate_totals[-1]
                results.append({
                    "site": "loveholidays",
                    "date": "15 Aug 2026",
                    "airport": "MAN → HER/CHQ",
                    "board": "All Inclusive",
                    "total": total,
                    "ppp": total / 2,
                    "notes": "Heuristic price extraction",
                })
        else:
            # Try to find structured JSON price data in scripts
            scripts = await page.evaluate("Array.from(document.querySelectorAll('script[type=\"application/ld+json\"]')).map(s => s.textContent)")
            for s in scripts:
                try:
                    data = json.loads(s)
                    print(f"  JSON-LD: {str(data)[:200]}")
                except Exception:
                    pass

            # Try to find any __NEXT_DATA__ or window.__data__
            next_data = await page.evaluate("window.__NEXT_DATA__ ? JSON.stringify(window.__NEXT_DATA__).substring(0, 2000) : null")
            if next_data:
                print(f"  __NEXT_DATA__ snippet: {next_data[:500]}")
            results.append({"site": "loveholidays", "error": "No prices found on page"})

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
    print("\n--- On the Beach ---")
    results = []
    # On the Beach uses a search form approach
    # Try direct search URL
    search_url = (
        "https://www.onthebeach.co.uk/search"
        "?adults=2&children=0&duration=9"
        "&departureAirportCode=MAN"
        "&destinationId=crete"
        "&departureDate=2026-08-15"
    )
    hotel_url = "https://www.onthebeach.co.uk/hotels/greece/crete/rethymno/the-syntopia-hotel"

    context = await browser.new_context(ignore_https_errors=True, 
        user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_page(context)

        # First try the hotel direct page
        print(f"  Loading hotel page: {hotel_url}")
        await page.goto(hotel_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)

        # Accept cookies
        for sel in ["#onetrust-accept-btn-handler", "button:has-text('Accept All')",
                    "button:has-text('Accept all cookies')", "[data-testid='accept-cookies']",
                    "button:has-text('Got it')"]:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    print(f"  Accepted cookies via {sel}")
                    await page.wait_for_timeout(1500)
                    break
            except Exception:
                pass

        await page.screenshot(path="/tmp/otb_loaded.png", full_page=False)
        page_text = await page.inner_text("body")

        # Check for block
        if any(kw in page_text.lower() for kw in ["captcha", "robot", "blocked", "access denied", "403"]):
            print("  Block/CAPTCHA detected on hotel page")
            results.append({"site": "On the Beach", "error": "Bot detection"})
            return results

        prices_found = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text)
        numeric = sorted([float(p.replace(",", "")) for p in prices_found if 200 < float(p.replace(",", "")) < 20000])
        print(f"  Prices found on hotel page: {numeric[:10]}")

        # Try search with parameters on hotel page
        search_params_url = (
            f"{hotel_url}"
            "?adults=2&children=0&duration=9"
            "&departureAirportCode=MAN&departureDate=15/08/2026"
        )
        await page.goto(search_params_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)
        await page.screenshot(path="/tmp/otb_params.png", full_page=False)

        page_text2 = await page.inner_text("body")
        prices2 = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text2)
        numeric2 = sorted([float(p.replace(",", "")) for p in prices2 if 200 < float(p.replace(",", "")) < 20000])
        print(f"  Prices found with params: {numeric2[:10]}")

        # Try On the Beach's actual search
        print(f"  Trying OTB search: {search_url}")
        await page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)

        page_text3 = await page.inner_text("body")

        if any(kw in page_text3.lower() for kw in ["captcha", "robot", "blocked"]):
            print("  CAPTCHA on search page")
            results.append({"site": "On the Beach", "error": "Bot detection on search"})
            return results

        # Look for Syntopia in results
        syntopia_idx = page_text3.lower().find("syntopia")
        if syntopia_idx >= 0:
            snippet = page_text3[max(0, syntopia_idx-50):syntopia_idx+400]
            print(f"  Found Syntopia: {snippet[:300]}")
            prices_near = re.findall(r"£([\d,]+)", snippet)
            if prices_near:
                total = float(prices_near[0].replace(",", ""))
                results.append({
                    "site": "On the Beach",
                    "date": "15 Aug 2026",
                    "airport": "MAN",
                    "board": "All Inclusive / Room Only",
                    "total": total,
                    "ppp": total / 2,
                    "notes": "From search results",
                })
        else:
            prices3 = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text3)
            numeric3 = sorted([float(p.replace(",", "")) for p in prices3 if 200 < float(p.replace(",", "")) < 20000])
            print(f"  Search page prices: {numeric3[:10]}")
            if numeric3:
                results.append({
                    "site": "On the Beach",
                    "date": "15 Aug 2026",
                    "airport": "MAN",
                    "board": "TBC",
                    "total": numeric3[-1],
                    "ppp": numeric3[-1] / 2,
                    "notes": "Heuristic - Syntopia not in results view",
                })
            else:
                results.append({"site": "On the Beach", "error": "No prices found"})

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
    print("\n--- easyJet Holidays ---")
    results = []
    hotel_url = "https://www.easyjet.com/en/holidays/greece/crete/rethymnon/the-syntopia"
    search_url = (
        "https://www.easyjet.com/en/holidays/search"
        "#adults=2&children=0&infants=0"
        "&departing=15%2F08%2F2026&duration=9"
        "&departure[]=MAN"
        "&destination=crete-rethymnon"
    )

    context = await browser.new_context(ignore_https_errors=True, 
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        viewport={"width": 1440, "height": 900},
        locale="en-GB",
        timezone_id="Europe/London",
    )
    try:
        page = await new_page(context)
        print(f"  Loading: {hotel_url}")
        await page.goto(hotel_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)

        # Accept cookies
        for sel in ["#ensAcceptAll", "button:has-text('Accept all')", "#onetrust-accept-btn-handler",
                    "button:has-text('Accept All')", "[data-test='btn-accept-all']"]:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    print(f"  Accepted cookies via {sel}")
                    await page.wait_for_timeout(1500)
                    break
            except Exception:
                pass

        await page.screenshot(path="/tmp/ej_loaded.png", full_page=False)
        page_text = await page.inner_text("body")

        if any(kw in page_text.lower() for kw in ["captcha", "robot", "blocked", "access denied"]):
            print("  CAPTCHA/block detected")
            results.append({"site": "easyJet Holidays", "error": "Bot detection"})
            return results

        prices = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text)
        numeric = sorted([float(p.replace(",", "")) for p in prices if 200 < float(p.replace(",", "")) < 20000])
        print(f"  Prices on hotel page: {numeric[:10]}")

        # Try search URL
        print(f"  Trying search: {search_url}")
        await page.goto(search_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)
        await page.screenshot(path="/tmp/ej_search.png", full_page=False)

        page_text2 = await page.inner_text("body")
        syntopia_idx = page_text2.lower().find("syntopia")

        if syntopia_idx >= 0:
            snippet = page_text2[max(0, syntopia_idx-50):syntopia_idx+400]
            print(f"  Found Syntopia: {snippet[:300]}")
            prices_near = re.findall(r"£([\d,]+)", snippet)
            if prices_near:
                total = float(prices_near[0].replace(",", ""))
                results.append({
                    "site": "easyJet Holidays",
                    "date": "15 Aug 2026",
                    "airport": "MAN",
                    "board": "All Inclusive / Room Only",
                    "total": total,
                    "ppp": total / 2,
                    "notes": "From search results",
                })
        else:
            prices2 = re.findall(r"£([\d,]+(?:\.\d{2})?)", page_text2)
            numeric2 = sorted([float(p.replace(",", "")) for p in prices2 if 200 < float(p.replace(",", "")) < 20000])
            print(f"  Search page prices: {numeric2[:10]}")
            if numeric2:
                results.append({
                    "site": "easyJet Holidays",
                    "date": "15 Aug 2026",
                    "airport": "MAN",
                    "board": "TBC",
                    "total": numeric2[-1],
                    "ppp": numeric2[-1] / 2,
                    "notes": "Heuristic - Syntopia not directly found",
                })
            else:
                results.append({"site": "easyJet Holidays", "error": "No prices found"})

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
# Main
# ---------------------------------------------------------------------------
async def main():
    print("=" * 60)
    print("Syntopia Crete - Holiday Price Scraper")
    print(f"Run at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    all_results = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path=CHROMIUM_PATH,
            headless=True,
            args=make_browser_args(),
        )
        try:
            # Run scrapers (sequentially to avoid overwhelming sites)
            all_results.extend(await scrape_jet2(browser))
            all_results.extend(await scrape_loveholidays(browser))
            all_results.extend(await scrape_onthebeach(browser))
            all_results.extend(await scrape_easyjet(browser))
        finally:
            await browser.close()

    # Save screenshots info
    print("\n" + "=" * 60)
    print("RESULTS SUMMARY")
    print("=" * 60)

    valid = [r for r in all_results if "total" in r and r["total"]]
    errors = [r for r in all_results if "error" in r]

    valid.sort(key=lambda x: x["total"])

    if valid:
        print(f"\n{'Site':<22} {'Date':<16} {'Airport':<12} {'Board':<20} {'Total':>10} {'Per Person':>12} {'Notes'}")
        print("-" * 110)
        for r in valid:
            site = r.get("site", "?")
            date = r.get("date", "?")
            airport = r.get("airport", "?")
            board = r.get("board", "?")
            total = fmt_price(r.get("total"))
            ppp = fmt_price(r.get("ppp"))
            notes = r.get("notes", "")
            print(f"{site:<22} {date:<16} {airport:<12} {board:<20} {total:>10} {ppp:>12} {notes}")

        print("\n")
        best = valid[0]
        print(f"BEST VALUE: {best['site']} — {best['date']} departing {best['airport']}, "
              f"{best['board']}, {fmt_price(best['total'])} total ({fmt_price(best['ppp'])} pp)")

    if errors:
        print("\nSites with errors / blocks:")
        for r in errors:
            print(f"  {r.get('site', '?')}: {r.get('error', '?')}")

    # Save JSON results
    with open("/tmp/syntopia_results.json", "w") as f:
        json.dump(all_results, f, indent=2)
    print("\nFull results saved to /tmp/syntopia_results.json")
    print("Screenshots saved to /tmp/jet2_*.png, /tmp/lh_*.png, /tmp/otb_*.png, /tmp/ej_*.png")

    return all_results


if __name__ == "__main__":
    asyncio.run(main())
