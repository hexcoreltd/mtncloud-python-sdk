"""Inspect one layout's capability flags using GET only.

Run: uv run python examples/snapshot_capabilities.py --layout-id 327
"""

import argparse

from mtn_cloud import MtnCloudClient, MtnCloudError


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Inspect provision-type snapshot capability metadata."
    )
    parser.add_argument("--layout-id", required=True, type=int)
    parser.add_argument("--instance-type-id", type=int)
    args = parser.parse_args()
    if args.layout_id <= 0 or (args.instance_type_id is not None and args.instance_type_id <= 0):
        parser.error("IDs must be positive integers")
    try:
        with MtnCloudClient() as cloud:
            layout = cloud.instance_types.get_layout(
                args.layout_id, instance_type_id=args.instance_type_id
            )
            provision = layout.provision_type
            print(
                {
                    "layout_id": layout.id,
                    "has_snapshots": provision.has_snapshots if provision else None,
                    "has_memory_snapshots": provision.has_memory_snapshots if provision else None,
                }
            )
    except (MtnCloudError, ValueError) as exc:
        print(f"Capability discovery failed: {type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
