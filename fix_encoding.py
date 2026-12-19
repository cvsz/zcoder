import os

repo = "/home/cvsz/zcoder"
src_dir = os.path.join(repo, "src/zcoder")
python_files = []

for root, dirs, files in os.walk(src_dir):
    dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
    for f in files:
        if f.endswith(".py"):
            python_files.append(os.path.join(root, f))

fixed = 0
for f in python_files:
    try:
        with open(f, "rb") as fh:
            content = fh.read()
        # Try to decode as utf-8
        content.decode("utf-8")
    except UnicodeDecodeError:
        # Try cp1252 to utf-8 conversion
        try:
            content = content.decode("cp1252").encode("utf-8")
            with open(f, "wb") as fh:
                fh.write(content)
            fixed += 1
            relpath = os.path.relpath(f, src_dir)
            print(f"Fixed encoding: {relpath}")
        except Exception as e:
            relpath = os.path.relpath(f, src_dir)
            print(f"Could not fix: {relpath} - {e}")

print(f"\nTotal fixed: {fixed}")
