"""Despliega el contenido de `workspace/` (rama main) al workspace de prod de UNA empresa.

Uso:
    python deploy/deploy.py <Empresa> [--tipos Notebook,DataPipeline] [--origen <Carpeta>] [--dry-run]

Ejemplos:
    python deploy/deploy.py Converto --dry-run                 # solo lista lo que se publicaría
    python deploy/deploy.py Prueba --origen Converto           # ensayo en el WS de pruebas
    python deploy/deploy.py Converto --tipos Notebook,DataPipeline
"""
import argparse
import json
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FABRIC_API = "https://api.fabric.microsoft.com"


def run(*cmd):
    return subprocess.check_output(cmd, cwd=ROOT, text=True).strip()


def fail(msg):
    raise SystemExit(f"ERROR: {msg}")


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("empresa")
    p.add_argument("--tipos", default="Notebook",
                   help="Tipos de ítem separados por coma (por defecto: Notebook)")
    p.add_argument("--origen", default=None,
                   help="Carpeta de empresa a desplegar (por defecto, la misma que el destino)")
    p.add_argument("--dry-run", action="store_true",
                   help="Solo muestra qué se publicaría; no toca Fabric")
    return p.parse_args()


def listar_items(directorio):
    """Lee los .platform de cada ítem para mostrar tipo y nombre."""
    items = []
    for plat in Path(directorio).rglob(".platform"):
        try:
            meta = json.loads(plat.read_text(encoding="utf-8"))["metadata"]
            items.append((meta["type"], meta["displayName"]))
        except (KeyError, json.JSONDecodeError):
            items.append(("?", str(plat.parent.relative_to(directorio))))
    return sorted(items)


def main():
    args = parse_args()

    config = yaml.safe_load((ROOT / "deploy" / "empresas.yml").read_text(encoding="utf-8"))
    empresas = config["empresas"]
    if args.empresa not in empresas:
        fail(f"Empresa desconocida: {args.empresa}. Opciones: {list(empresas)}")
    cfg = empresas[args.empresa]
    origen = args.origen or args.empresa

    if cfg["workspace_id"] in ("", "PENDIENTE"):
        fail(f"Falta workspace_id de {args.empresa} en deploy/empresas.yml")

    # 1. Repo: solo desde main, limpio y al día con origin
    if run("git", "branch", "--show-current") != "main":
        fail("Despliega solo desde la rama main.")
    if run("git", "status", "--porcelain"):
        fail("Hay cambios sin commitear.")
    run("git", "fetch", "origin")
    if run("git", "rev-parse", "HEAD") != run("git", "rev-parse", "origin/main"):
        fail("Tu main local no coincide con origin/main (haz git pull).")

    # 2. Sesión de az login (tenant opcional)
    tenant = run("az", "account", "show", "--query", "tenantId", "-o", "tsv")
    esperado = cfg.get("tenant_id")
    if esperado and tenant != esperado:
        fail(f"Tenant de la sesión ({tenant}) distinto al esperado ({esperado}).")
    print(f"Tenant de la sesión: {tenant}")

    # 3. El workspace destino existe, lo ve tu sesión y es el que esperas
    nombre_real = run(
        "az", "rest", "--method", "get", "--resource", FABRIC_API,
        "--url", f"{FABRIC_API}/v1/workspaces/{cfg['workspace_id']}",
        "--query", "displayName", "-o", "tsv",
    )
    esperado_nombre = cfg.get("nombre_workspace")
    if esperado_nombre and esperado_nombre != "PENDIENTE" and nombre_real != esperado_nombre:
        fail(f"El workspace es '{nombre_real}', se esperaba '{esperado_nombre}'.")

    # 4. Carpetas a publicar: _shared + empresa
    carpetas = ["_shared", origen]
    existentes = [c for c in carpetas if (ROOT / "workspace" / c).exists()]
    if origen not in existentes:
        fail(f"No existe workspace/{origen}")

    with tempfile.TemporaryDirectory() as tmp:
        for nombre in existentes:
            shutil.copytree(ROOT / "workspace" / nombre, tmp, dirs_exist_ok=True)

        # parameter.yml solo si tiene contenido real (no solo comentarios)
        param = ROOT / "deploy" / "parameter.yml"
        if param.exists() and yaml.safe_load(param.read_text(encoding="utf-8")):
            shutil.copy(param, tmp)

        tipos = [t.strip() for t in args.tipos.split(",") if t.strip()]
        items = listar_items(tmp)
        en_alcance = [i for i in items if i[0] in tipos]

        print(f"\nDestino : {nombre_real} ({cfg['workspace_id']})")
        print(f"Ambiente: {cfg['environment']}")
        print(f"Carpetas: {existentes}")
        print(f"Tipos en alcance: {tipos}")
        print(f"Ítems en el repo: {dict(Counter(t for t, _ in items))}")
        print(f"Se publicarán {len(en_alcance)} ítems:")
        for tipo, nombre in en_alcance:
            print(f"  - [{tipo}] {nombre}")

        if args.dry_run:
            print("\n--dry-run: no se publicó nada.")
            return

        if input(f"\nEscribe '{args.empresa}' para desplegar: ") != args.empresa:
            fail("Cancelado.")

        # Import tardío: el dry-run funciona sin tener fabric-cicd cargado
        from fabric_cicd import FabricWorkspace, publish_all_items

        ws = FabricWorkspace(
            workspace_id=cfg["workspace_id"],
            environment=cfg["environment"],
            repository_directory=tmp,
            item_type_in_scope=tipos,
        )
        publish_all_items(ws)
        print("\nDespliegue terminado. Valida en Fabric que todo quedó como esperas.")


if __name__ == "__main__":
    main()