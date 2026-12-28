"""Publish the dashboard to the Power BI service. Power BI Desktop is not needed.

Opens a browser window for you to sign in with a work or school account. The target
workspace must already exist, and you need the Contributor role on it.

Usage:
    pip install -r powerbi/requirements.txt
    python powerbi/publish.py --workspace "SQL Murder Mystery"
"""
import argparse
from pathlib import Path

from azure.identity import InteractiveBrowserCredential
from fabric_cicd import FabricWorkspace, publish_all_items


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workspace", required=True, help="Name of an existing Power BI workspace")
    args = ap.parse_args()
    publish_all_items(FabricWorkspace(
        workspace_name=args.workspace,
        repository_directory=str(Path(__file__).resolve().parent),
        item_type_in_scope=["SemanticModel", "Report"],
        token_credential=InteractiveBrowserCredential(),
    ))


if __name__ == "__main__":
    main()
