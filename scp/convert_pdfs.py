import os
import sys
import pdfplumber
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

pdf_dir = r"d:\Workbench\IdeaProject\slleo\front\marine\console\scp\example"
txt_output_dir = pdf_dir

pdf_files = sorted([f for f in os.listdir(pdf_dir) if f.endswith('.pdf')])

print(f"Found {len(pdf_files)} PDF files. Converting to TXT...\n")

for i, pdf_file in enumerate(pdf_files, 1):
    pdf_path = os.path.join(pdf_dir, pdf_file)
    txt_file = pdf_file.replace('.pdf', '.txt')
    txt_path = os.path.join(txt_output_dir, txt_file)
    
    try:
        with pdfplumber.open(pdf_path) as pdf:
            text = ""
            for page in pdf.pages:
                text += page.extract_text() + "\n"
        
        with open(txt_path, 'w', encoding='utf-8') as f:
            f.write(text)
        
        print(f"[{i}/10] OK {pdf_file} -> {txt_file} ({len(text)} chars)")
    except Exception as e:
        print(f"[{i}/10] FAIL {pdf_file} - Error: {e}")

print("\nConversion complete!")
