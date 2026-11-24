"""Teste real de download, sem Telegram.

Usa as mesmas funções do bot (download, preparo de mídia para iPhone e texto
da publicação) e mostra o resultado de cada link.

Uso:
    python tools/selftest_local.py                 # links de selftest_urls.json
    python tools/selftest_local.py <link> [<link>]  # links avulsos
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "0:selftest")
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="flaviobot-selftest-"))
spec = importlib.util.spec_from_file_location("flaviobot", ROOT / "bot.py")
bot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bot)


def main(argv):
    targets = {f"link{i + 1}": u for i, u in enumerate(argv)} if argv else bot.selftest_urls()
    if not targets:
        print("Nenhum link. Preencha selftest_urls.json ou passe links na linha de comando.")
        return 1
    failures = 0
    for name, url in targets.items():
        t0 = time.time()
        files = []
        try:
            site, files, _ = bot.fetch_with_subs(url, include_subs=False)
            items, warns = bot.prepare(files, lambda t: None)
            caption = bot.fetch_post_caption(site, url, bot.job_directory(files))
            videos = [f for k, f in items if k == "video"]
            compat = all(bot.ios_compatible(bot.probe(v), v) for v in videos)
            ok = bool(items) and compat
            print(f"{'OK ' if ok else 'ERRO'} {name:10} {site:9} {int(time.time() - t0):4}s "
                  f"itens={len(items)} tipos={sorted({k for k, _ in items})} iphone={'sim' if compat else 'NAO'} "
                  f"texto={'sim' if caption else 'nao'} {('| ' + caption[:60].replace(chr(10), ' ')) if caption else ''}"
                  f"{' | avisos: ' + '; '.join(warns) if warns else ''}")
            failures += not ok
        except Exception as e:
            failures += 1
            detail = getattr(e, "detail", "")
            print(f"ERRO {name:10} {int(time.time() - t0):4}s {type(e).__name__}: {e} {detail[-400:]!r}")
        finally:
            if files:
                job = bot.job_directory(files)
                if job: shutil.rmtree(job, ignore_errors=True)
    print(f"\n{len(targets) - failures}/{len(targets)} links funcionando")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
