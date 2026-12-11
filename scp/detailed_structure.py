import os
import re

txt_dir = r"d:\Workbench\IdeaProject\slleo\front\marine\console\scp\example"
txt_files = sorted([f for f in os.listdir(txt_dir) if f.endswith('.txt')])

print("=" * 100)
print("DETAILED STRUCTURE ANALYSIS OF 10 SCP SOFTWARE PAPERS")
print("=" * 100)

section_patterns = []

for i, txt_file in enumerate(txt_files, 1):
    txt_path = os.path.join(txt_dir, txt_file)
    
    with open(txt_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    lines = content.split('\n')
    
    print(f"\n[{i}/10] {txt_file}")
    print("-" * 100)
    
    # Extract sections with numbers like "1.", "2.", etc.
    sections = []
    subsections = []
    
    for line in lines:
        line_stripped = line.strip()
        
        # Match top-level sections (1. 2. 3. etc.)
        if re.match(r'^[\d]+\.\s+[A-Z]', line_stripped):
            section = line_stripped[:70]
            sections.append(section)
            print(f"  {section}")
        
        # Match subsections (1.1, 1.2, 2.1, etc.)
        elif re.match(r'^[\d]+\.[\d]+\s+', line_stripped):
            subsection = line_stripped[:65]
            subsections.append(subsection)
    
    section_patterns.append({
        'paper': i,
        'filename': txt_file[:35],
        'sections': sections,
        'subsections_count': len(subsections)
    })
    
    if len(sections) > 0:
        print(f"  Total main sections: {len(sections)} | Subsections: {len(subsections)}")

print("\n" + "=" * 100)
print("SECTION PATTERN ANALYSIS")
print("=" * 100)

# Collect all section names and count frequencies
section_names = []
for pattern in section_patterns:
    for section in pattern['sections']:
        # Extract just the name part after the number
        name = re.sub(r'^[\d]+\.\s+', '', section).strip()
        section_names.append(name)

# Count and sort
from collections import Counter
section_counter = Counter(section_names)

print("\nMost common section names across 10 papers:")
for name, count in section_counter.most_common(15):
    print(f"  ({count}x) {name[:60]}")

print("\n" + "=" * 100)
print("STRUCTURE SUMMARY")
print("=" * 100)

avg_sections = sum(len(p['sections']) for p in section_patterns) / len(section_patterns)
print(f"Average main sections per paper: {avg_sections:.1f}")
print(f"Range: {min(len(p['sections']) for p in section_patterns)} - {max(len(p['sections']) for p in section_patterns)}")

print("\n" + "=" * 100)
