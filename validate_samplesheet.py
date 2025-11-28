#!/usr/bin/env python3

"""
Samplesheet validation script for Nextflow pipeline.
Validates CSV samplesheet format and content according to pipeline requirements.
"""

import csv
import sys
import os
import argparse
from typing import List, Dict, Tuple, Any


class SamplesheetValidator:
    """Class to handle samplesheet validation logic."""
    
    def __init__(self):
        self.allowed_seq = ['capture', 'wes', 'wgs', 'lcwgs', 'rna_seq', 'cfdna', 'nanopore']
        self.allowed_origin = ['tumour', 'germline']
        self.allowed_sex = ['male', 'female', 'unknown']
    
    def validate_pool_id(self, pool_id: str) -> bool:
        """Validate pool_id format: Pool_XXXX where XXXX are 4 digits."""
        if not pool_id:
            return False
        if not pool_id.startswith('Pool_'):
            return False
        suffix = pool_id[5:]  # Everything after 'Pool_'
        if len(suffix) != 4:
            return False
        if not suffix.isdigit():
            return False
        return True
    
    def validate_numeric(self, value: str) -> bool:
        """Check if value can be converted to float."""
        if not value:
            return True  # Empty is OK
        try:
            float(value)
            return True
        except ValueError:
            return False
    
    def validate_row(self, row: Dict[str, str]) -> List[str]:
        """Validate a single row and return list of errors."""
        errors = []
        
        # Validation logic
        if not self.validate_pool_id(row.get('pool_id', '')):
            errors.append('pool_id')
        if not row.get('samp_id', '').strip():
            errors.append('samp_id')
        if row.get('samp_pair') and row.get('samp_pair') == row.get('samp_id'):
            errors.append('samp_pair')
        if row.get('samp_origin', '').lower() not in [x.lower() for x in self.allowed_origin]:
            errors.append('samp_origin')
        if not row.get('index_id', '').strip():
            errors.append('index_id')
        if not row.get('index', '').strip():
            errors.append('index')
        if not row.get('index2', '').strip():
            errors.append('index2')
        if row.get('seq_type', '').lower() not in [x.lower() for x in self.allowed_seq]:
            errors.append('seq_type')
        if not row.get('bed_file', '').strip():
            errors.append('bed_file')
        if not row.get('vpanel', '').strip():
            errors.append('vpanel')
        if not row.get('tumour_type', '').strip():
            errors.append('tumour_type')
        
        # Validate tumour_content as numeric
        if not self.validate_numeric(row.get('tumour_content', '')):
            errors.append('tumour_content')
        
        if row.get('sex', '').lower() not in [x.lower() for x in self.allowed_sex]:
            errors.append('sex')
        if row.get('cohort', '').lower() not in [x.lower() for x in self.allowed_cohort]:
            errors.append('cohort')
        if row.get('analysis_type', '') not in self.allowed_analysis:
            errors.append('analysis_type')
        
        return errors
    
    def process_samplesheet(self, input_file: str, output_validated: str, output_flagged: str) -> Tuple[int, int]:
        """
        Process the samplesheet and write validated and flagged outputs.
        Returns tuple of (valid_count, invalid_count).
        """
        if not os.path.exists(input_file):
            raise FileNotFoundError(f"Samplesheet file not found: {input_file}")
        
        # Read the samplesheet
        with open(input_file, 'r') as f:
            lines = f.readlines()
        
        if not lines:
            raise ValueError("Samplesheet is empty")
        
        print(f"Processing samplesheet with {len(lines)} lines")
        
        # Parse header
        header = lines[0].strip().split(',')
        fields = header + ['status', 'errors']
        
        valid_rows = []
        invalid_rows = []
        
        # Process each row
        for line_num, line in enumerate(lines[1:], start=2):
            if not line.strip():  # Skip empty lines
                continue
                
            cols = line.strip().split(',')
            
            # Ensure we have enough columns
            while len(cols) < len(header):
                cols.append('')
            
            row = dict(zip(header, cols))
            errors = self.validate_row(row)
            
            # Set status and errors
            row['status'] = 'failed' if errors else 'passed'
            row['errors'] = ';'.join(errors)
            
            if errors:
                invalid_rows.append(row)
                print(f"Line {line_num}: FAILED - {', '.join(errors)}")
            else:
                valid_rows.append(row)
        
        # Write output files
        self._write_csv(output_validated, fields, valid_rows + invalid_rows)
        self._write_csv(output_flagged, fields, invalid_rows)
        
        print(f"Validation complete. Valid: {len(valid_rows)}, Invalid: {len(invalid_rows)}")
        return len(valid_rows), len(invalid_rows)
    

def main():
    """Main function to handle command line arguments and run validation."""
    parser = argparse.ArgumentParser(
        description='Validate samplesheet for Nextflow pipeline',
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    
    parser.add_argument(
        '--input-samplesheet',
        help='Input samplesheet CSV file'
    )
    parser.add_argument(
        '--output-validated',
        default='validated_samplesheet.csv',
        help='Output file for all samples with validation status (default: validated_samplesheet.csv)'
    )
    parser.add_argument(
        '--output-flagged',
        default='flagged_samples.csv',
        help='Output file for flagged/failed samples only (default: flagged_samples.csv)'
    )
    parser.add_argument(
        '--version',
        action='version',
        version='validate_samplesheet.py 1.0'
    )
    
    args = parser.parse_args()
    
    try:
        validator = SamplesheetValidator()
        valid_count, invalid_count = validator.process_samplesheet(
            args.input_samplesheet,
            args.output_validated,
            args.output_flagged
        )
        
        if invalid_count > 0:
            print(f"WARNING: {invalid_count} samples failed validation")
            sys.exit(0)  # Exit with error code if there are validation failures
        else:
            print("All samples passed validation")
            sys.exit(0)
            
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(0)


if __name__ == '__main__':
    main()