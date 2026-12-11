import os
import re

txt_dir = r"d:\Workbench\IdeaProject\slleo\front\marine\console\scp\example"
txt_files = sorted([f for f in os.listdir(txt_dir) if f.endswith('.txt')])

print("=" * 80)
print("SCP SOFTWARE TRACK PAPERS ANALYSIS")
print("=" * 80)

results = []

for i, txt_file in enumerate(txt_files, 1):
    txt_path = os.path.join(txt_dir, txt_file)
    
    with open(txt_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    # Extract basic info
    lines = content.split('\n')
    char_count = len(content)
    word_count = len(content.split())
    page_count = max(1, char_count // 4000)  # rough estimate
    
    # Try to find title
    title = "N/A"
    for line in lines[5:20]:
        if len(line.strip()) > 10 and not line.startswith('Science'):
            title = line.strip()[:60]
            break
    
    # Look for sections
    sections = []
    for line in lines:
        if re.match(r'^[\d]+\..*', line.strip()):
            sections.append(line.strip()[:50])
    
    # Count figures and tables
    fig_count = len(re.findall(r'Fig\.|Figure', content, re.IGNORECASE))
    table_count = len(re.findall(r'Table \d+|Table:', content, re.IGNORECASE))
    
    # Extract year from filename
    year_match = re.search(r'202[0-9]', txt_file)
    year = year_match.group(0) if year_match else "N/A"
    
    result = {
        'index': i,
        'filename': txt_file[:40],
        'year': year,
        'title': title,
        'chars': char_count,
        'words': word_count,
        'est_pages': page_count,
        'figs': fig_count,
        'tables': table_count,
        'sections': len(sections)
    }
    results.append(result)
    
    print(f"\n[{i}/10] {txt_file}")
    print(f"  Year: {year}")
    print(f"  Title: {title}")
    print(f"  Size: {char_count:,} chars | {word_count:,} words | ~{page_count} pages")
    print(f"  Figures: {fig_count} | Tables: {table_count} | Sections detected: {len(sections)}")
    if len(sections) > 0:
        print(f"  First section: {sections[0]}")

print("\n" + "=" * 80)
print("SUMMARY STATISTICS")
print("=" * 80)

avg_chars = sum(r['chars'] for r in results) / len(results)
avg_words = sum(r['words'] for r in results) / len(results)
avg_pages = sum(r['est_pages'] for r in results) / len(results)
avg_figs = sum(r['figs'] for r in results) / len(results)
avg_tables = sum(r['tables'] for r in results) / len(results)

print(f"Average characters: {avg_chars:,.0f}")
print(f"Average words: {avg_words:,.0f}")
print(f"Estimated pages: {avg_pages:.1f}")
print(f"Average figures: {avg_figs:.1f}")
print(f"Average tables: {avg_tables:.1f}")

min_pages = min(r['est_pages'] for r in results)
max_pages = max(r['est_pages'] for r in results)
print(f"Page range: {min_pages} - {max_pages}")

print("\n" + "=" * 80)
