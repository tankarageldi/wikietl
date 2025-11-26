import requests
from bs4 import BeautifulSoup
import csv
import os
import json
import time
import re
from datetime import datetime
import anthropic
import dotenv

dotenv.load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")

# Fixed: Removed Markdown formatting from URLs
BASE_URL = "https://en.wikipedia.org"
START_URL = "https://en.wikipedia.org/wiki/History_by_country"
OUTPUT_FILE = "supabase_history_import.csv"
COUNTRY_LIMIT = 228

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

def get_current_timestamp():
    return datetime.now().isoformat()

def clean_text(text):
    text = re.sub(r'\[\d+\]', '', text)
    return " ".join(text.split())

def fetch_country_links():
    print(f"Fetching list of countries from {START_URL}...")
    
    try:
        response = requests.get(START_URL, headers=HEADERS)
        response.raise_for_status()
    except Exception as e:
        print(f"Failed to load main page: {e}")
        return []

    soup = BeautifulSoup(response.content, 'html.parser')
    
    content_div = soup.find('div', {'id': 'mw-content-text'})
    links = []
    
    if not content_div:
        print("Could not find content div. Wikipedia structure might have changed.")
        return []

    for link in content_div.select('ul li a'):
        href = link.get('href')
        title = link.get('title')
        
        if href and title and "/wiki/" in href:
            if ":" not in title and "History of" in title: 
                links.append({
                    "country": title.replace("History of ", ""),
                    "url": BASE_URL + href
                })
            elif ":" not in title and href.startswith("/wiki/History_of_"):
                 links.append({
                    "country": title,
                    "url": BASE_URL + href
                })

    unique_links = {v['url']: v for v in links}.values()
    links = list(unique_links)

    print(f"Found {len(links)} potential country pages.")
    return links

def extract_events_with_claude(country_name, raw_text):
    
    truncated_text = raw_text[:100000] 

    prompt = f"""
    I have the text from the Wikipedia page for "History of {country_name}".
    
    I need you to extract significant historical events from this text.
    Return a STRICT JSON array of objects. 
    
    RULES:
    1. Do not include markdown formatting, ```json blocks, or explanation. Just the raw JSON array.
    2. ESCAPE all double quotes inside strings with a backslash (e.g. \\"). 
    3. Ensure strictly valid JSON syntax.
    
    Each object must have these keys:
    - "year": The year of the event (string, e.g., "[year] for [year] CE" or "-[year] for [year] BC").
    - "title": A short title of the event (max 10 words).
    - "description": A detailed summary of what happened(minimum 100 words)
    - "category": Choose one from: [Religion, Social Changes, War, Politics, Culture & Arts, Discoveries, Natural Disasters, Economics].
    
    Extract 30 of the significant historical events found in the text.
    
    Here is the text:
    {truncated_text}
    """

    try:
        message = client.messages.create(
            model="claude-3-5-haiku-20241022", 
            max_tokens=4096, 
            temperature=0,
            system="You are a data extraction assistant. You output valid JSON only.",
            messages=[
                {"role": "user", "content": prompt}
            ]
        )
        
        response_text = message.content[0].text.strip()
        
        # 1. Try Clean JSON Parsing
        try:
            # Strip potential markdown wrapping
            if "```json" in response_text:
                response_text = response_text.split("```json")[1].split("```")[0].strip()
            elif "```" in response_text:
                response_text = response_text.split("```")[1].split("```")[0].strip()

            start_idx = response_text.find('[')
            end_idx = response_text.rfind(']')
            
            if start_idx != -1 and end_idx != -1:
                json_str = response_text[start_idx : end_idx + 1]
                data = json.loads(json_str)
                return data
            else:
                raise ValueError("No JSON brackets found")
            
        except json.JSONDecodeError as json_err:
            print(f"   [WARN] Strict JSON parsing failed ({json_err}). Attempting regex fallback...")
            
            # 2. Resilient Regex Fallback
            # Matches { ... } blocks loosely. 
            # Note: This might fail if "}" is inside a description, but it's a good backup.
            # We use non-greedy matching .*? 
            matches = re.finditer(r'\{.*?\}', response_text, re.DOTALL)
            data = []
            
            for match in matches:
                try:
                    obj_str = match.group()
                    obj = json.loads(obj_str)
                    if "year" in obj and "title" in obj: # Basic validation
                        data.append(obj)
                except:
                    continue # Skip this single malformed object
            
            if len(data) > 0:
                print(f"   [INFO] Recovered {len(data)} events using regex fallback.")
                return data
            else:
                print(f"   [DEBUG] Regex fallback failed. Response snippet: {response_text[:100]}...")
                return []

    except Exception as e:
        print(f"Error communicating with Claude or parsing JSON for {country_name}: {e}")
        return []

def main():
    headers = ['id', 'year', 'title', 'description', 'category', 'created_at', 'updated_at']
    file_exists = os.path.isfile(OUTPUT_FILE)
    
    with open(OUTPUT_FILE, mode='a', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        if not file_exists:
            writer.writeheader()

        country_links = fetch_country_links()
        
        if not country_links:
            print("No links found. Exiting.")
            return

        if COUNTRY_LIMIT:
            country_links = country_links[:COUNTRY_LIMIT]

        for index, item in enumerate(country_links):
            country = item['country']
            url = item['url']
            
            print(f"[{index+1}/{len(country_links)}] Scraping: {country}...")
            
            try:
                page_resp = requests.get(url, headers=HEADERS)
                page_soup = BeautifulSoup(page_resp.content, 'html.parser')
                
                paragraphs = page_soup.select('div#mw-content-text p')
                raw_text = " ".join([p.get_text() for p in paragraphs])
                raw_text = clean_text(raw_text)

                if len(raw_text) < 500:
                    print(f"Skipping {country} - Text too short.")
                    continue

                print(f"   -> Analyzing text with Claude...")
                events = extract_events_with_claude(country, raw_text)
                
                count = 0
                timestamp = get_current_timestamp()
                
                for event in events:
                    title = str(event.get('title', '')).replace('"', "'")
                    desc = str(event.get('description', '')).replace('"', "'")
                    category = str(event.get('category', '')).replace('"', "'")
                    year = str(event.get('year', '')).replace('"', "'")

                    row = {
                        'id': '', 
                        'year': year,
                        'title': title,
                        'description': desc,
                        'category': category,
                        'created_at': timestamp,
                        'updated_at': timestamp
                    }
                    writer.writerow(row)
                    count += 1
                
                print(f"   -> Saved {count} events.")
                time.sleep(1) 

            except Exception as e:
                print(f"Error processing {country}: {e}")

    print(f"\nDone! Data saved to {OUTPUT_FILE}")

if __name__ == "__main__":
    main()