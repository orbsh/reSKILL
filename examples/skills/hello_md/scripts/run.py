import argparse
import json

parser = argparse.ArgumentParser()
parser.add_argument("--name", default="world")
args = parser.parse_args()
print(json.dumps({"message": f"Hello, {args.name}!"}, ensure_ascii=False))
