"""Read-only: size of every top-level entry of C:\\ (run elevated so hidden/system folders are readable)."""
import os


def size(path):
    total = 0
    stack = [path]
    while stack:
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.stat(follow_symlinks=False).st_file_attributes & 0x400:
                                continue
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total / 1e9


rows = []
for e in os.scandir("C:/"):
    try:
        if e.is_dir(follow_symlinks=False):
            if e.stat(follow_symlinks=False).st_file_attributes & 0x400:
                continue
            rows.append((size(e.path), e.name))
        else:
            rows.append((e.stat(follow_symlinks=False).st_size / 1e9, e.name))
    except OSError:
        rows.append((0.0, e.name + " (denied)"))
rows.sort(reverse=True)
for g, n in rows[:15]:
    print(f"{g:8.2f} GB  {n}")
print(f"{sum(g for g, _ in rows):8.2f} GB  total")
