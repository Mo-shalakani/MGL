"""
directory_search.py

Searches for sequencing run directories matching one or more wildcard patterns.
Outputs the matched directories into a CSV file.
"""

import os
import fnmatch
import pandas as pd


def search_tool(data_path_parameter, keyword, output_file):
    """
    Searches for directories inside the given target directory that match one or more wildcard patterns
    and saves the results in a CSV file.

    Parameters:
        data_path_parameter (str): The path to the directory where subdirectories are searched.
        keyword (str | list | tuple): Wildcard pattern(s) to match directory names.
            Example: "*_A00420_*_*" or ["*_A00420_*_*", "*_LH00575_*_*"]
        output_file (str): The CSV file where filtered directories will be saved.

    Output CSV Format:
        | Directory Name       | Full Path |
    """
    try:
        patterns = list(keyword) if isinstance(keyword, (list, tuple, set)) else [keyword]

        list_of_everything = os.listdir(data_path_parameter)
        matched_directories = []

        print(f"Checking directory: {data_path_parameter}")

        for directory in list_of_everything:
            full_path = os.path.join(data_path_parameter, directory)
            if os.path.isdir(full_path):
                if any(fnmatch.fnmatch(directory, pat) for pat in patterns):
                    matched_directories.append({"Directory Name": directory, "Full Path": full_path})

        if not matched_directories:
            pd.DataFrame(columns=["Directory Name", "Full Path"]).to_csv(output_file, index=False)
            print(f"1️⃣ ⚠️ No matching directories found. Wrote empty output: {output_file}")
        else:
            df = pd.DataFrame(matched_directories)
            df.to_csv(output_file, index=False)
            print(f"1️⃣ ✅ Directories saved to {output_file}")

    except FileNotFoundError:
        print(f"Error: The directory '{data_path_parameter}' does not exist.")
    except PermissionError:
        print("Error: Permission denied. Cannot access the directory.")
    except Exception as e:
        print(f"Unexpected error occurred: {e}")
