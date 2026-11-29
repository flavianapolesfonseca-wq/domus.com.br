#!/usr/bin/env python3
"""Ferramenta de edição de vídeo curto da skill editar-video.

Depende apenas do Python 3 e do ffmpeg/ffprobe. Nunca altera o arquivo original:
tudo é gravado na pasta de saída indicada.

Subcomandos:
  info       VIDEO                         -> duração, resolução, orientação, áudio
  silencios  VIDEO [--min 0.6] [--db -35]  -> trechos de fala (JSON) sem os silêncios
  cortar     VIDEO PLANO.json SAIDA.mp4 [--vertical] [--sem-audio-norm]
  legendas   LEGENDA.srt PLANO.json SAIDA.srt   -> ajusta a legenda original aos cortes
  queimar    VIDEO.mp4 LEGENDA.srt SAIDA.mp4 [--cor FFFFFF] [--tamanho 14]
  quadros    VIDEO.mp4 PASTA                    -> 3 imagens (início, meio, fim) para prévia

PLANO.json é uma lista de trechos, na ordem em que entram no vídeo final:
  [{"inicio": 3.2, "fim": 9.8}, {"inicio": 0.0, "fim": 3.0}]
"""
import argparse
import json
import os
import re
import subprocess
import sys


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("Erro ao rodar: " + " ".join(cmd) + "\n" + r.stderr[-2000:])
    return r


def probe(video):
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type,width,height", "-of", "json", video])
    d = json.loads(r.stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), None)
    a = any(s["codec_type"] == "audio" for s in d["streams"])
    dur = float(d["format"]["duration"])
    w, h = (v["width"], v["height"]) if v else (0, 0)
    return {"duracao": round(dur, 2), "largura": w, "altura": h,
            "orientacao": "vertical" if h > w else "horizontal" if w > h else "quadrado",
            "tem_audio": a}


def cmd_info(a):
    print(json.dumps(probe(a.video), ensure_ascii=False, indent=2))


def cmd_silencios(a):
    dur = probe(a.video)["duracao"]
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", a.video, "-af",
                        f"silencedetect=noise={a.db}dB:d={a.min}", "-f", "null", "-"],
                       capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    silencios = list(zip(starts, ends + [dur] * (len(starts) - len(ends))))
    fala, pos, folga = [], 0.0, 0.15  # folga evita cortar o começo/fim das palavras
    for s, e in silencios:
        if s - pos > 0.2:
            fala.append({"inicio": round(max(0, pos - folga), 2), "fim": round(min(dur, s + folga), 2)})
        pos = e
    if dur - pos > 0.2:
        fala.append({"inicio": round(max(0, pos - folga), 2), "fim": round(dur, 2)})
    total = sum(t["fim"] - t["inicio"] for t in fala)
    print(json.dumps({"duracao_original": dur, "duracao_sem_silencios": round(total, 2),
                      "silencios_encontrados": len(silencios), "trechos_de_fala": fala},
                     ensure_ascii=False, indent=2))


def ler_plano(p):
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    if isinstance(d, dict):
        d = d.get("trechos_de_fala") or d.get("trechos")
    return [(float(t["inicio"]), float(t["fim"])) for t in d]


def cmd_cortar(a):
    if os.path.abspath(a.video) == os.path.abspath(a.saida):
        sys.exit("A saída não pode ser o arquivo original.")
    info = probe(a.video)
    plano = ler_plano(a.plano)
    partes, rotulos = [], []
    for i, (s, e) in enumerate(plano):
        partes.append(f"[0:v]trim=start={s}:end={e},setpts=PTS-STARTPTS[v{i}]")
        if info["tem_audio"]:
            partes.append(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{i}]")
            rotulos.append(f"[v{i}][a{i}]")
        else:
            rotulos.append(f"[v{i}]")
    n = len(plano)
    if info["tem_audio"]:
        partes.append("".join(rotulos) + f"concat=n={n}:v=1:a=1[vc][ac]")
    else:
        partes.append("".join(rotulos) + f"concat=n={n}:v=1:a=0[vc]")
    if a.vertical:
        # reenquadra para 1080x1920 cortando as laterais pelo centro
        partes.append("[vc]scale=-2:1920,crop=1080:1920,setsar=1,fps=30[vo]")
    else:
        partes.append("[vc]fps=30,setsar=1[vo]")
    mapas = ["-map", "[vo]"]
    if info["tem_audio"]:
        if a.sem_audio_norm:
            partes.append("[ac]anull[ao]")
        else:
            partes.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11[ao]")
        mapas += ["-map", "[ao]"]
    os.makedirs(os.path.dirname(os.path.abspath(a.saida)), exist_ok=True)
    run(["ffmpeg", "-y", "-hide_banner", "-i", a.video, "-filter_complex", ";".join(partes),
         *mapas, "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", a.saida])
    antes, depois = info["duracao"], probe(a.saida)["duracao"]
    print(json.dumps({"arquivo": a.saida, "duracao_antes": antes, "duracao_depois": depois,
                      "trechos": n, "vertical": a.vertical}, ensure_ascii=False, indent=2))


def t2s(t):
    h, m, rest = t.replace(".", ",").split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def s2t(x):
    x = max(0.0, x)
    ms = int(round(x * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ler_srt(p):
    with open(p, encoding="utf-8-sig") as f:
        blocos = re.split(r"\n\s*\n", f.read().strip())
    out = []
    for b in blocos:
        linhas = [l for l in b.strip().splitlines() if l.strip()]
        idx = next((i for i, l in enumerate(linhas) if "-->" in l), None)
        if idx is None:
            continue
        ini, fim = [x.strip() for x in linhas[idx].split("-->")]
        out.append((t2s(ini), t2s(fim.split()[0]), "\n".join(linhas[idx + 1:])))
    return out


def cmd_legendas(a):
    plano = ler_plano(a.plano)
    novas, offset = [], 0.0
    for s, e in plano:
        for ini, fim, texto in ler_srt(a.srt):
            ci, cf = max(ini, s), min(fim, e)
            if cf - ci > 0.2:  # legenda (ou parte dela) dentro do trecho mantido
                novas.append((offset + ci - s, offset + cf - s, texto))
        offset += e - s
    with open(a.saida, "w", encoding="utf-8") as f:
        for i, (ini, fim, texto) in enumerate(novas, 1):
            f.write(f"{i}\n{s2t(ini)} --> {s2t(fim)}\n{texto}\n\n")
    print(json.dumps({"arquivo": a.saida, "legendas": len(novas)}, ensure_ascii=False, indent=2))


def cmd_queimar(a):
    info = probe(a.video)
    cor = a.cor.upper().lstrip("#")
    bgr = cor[4:6] + cor[2:4] + cor[0:2]  # o formato ASS usa BGR
    estilo = (f"FontName=Arial,FontSize={a.tamanho},Bold=1,PrimaryColour=&H00{bgr},"
              "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,Alignment=2,"
              f"MarginV={70 if info['orientacao'] == 'vertical' else 30}")
    srt = os.path.abspath(a.srt).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    vf = f"subtitles='{srt}':force_style='{estilo}'"
    run(["ffmpeg", "-y", "-hide_banner", "-i", a.video, "-vf", vf, "-c:v", "libx264",
         "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "copy",
         "-movflags", "+faststart", a.saida])
    print(json.dumps({"arquivo": a.saida}, ensure_ascii=False, indent=2))


def cmd_quadros(a):
    dur = probe(a.video)["duracao"]
    os.makedirs(a.pasta, exist_ok=True)
    arquivos = []
    for nome, t in [("inicio", min(1.0, dur * 0.1)), ("meio", dur / 2), ("fim", max(0, dur - 1.0))]:
        p = os.path.join(a.pasta, f"previa-{nome}.jpg")
        run(["ffmpeg", "-y", "-hide_banner", "-ss", str(t), "-i", a.video, "-frames:v", "1", "-q:v", "3", p])
        arquivos.append(p)
    print(json.dumps({"quadros": arquivos}, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description="Edição de vídeo curto (skill editar-video)")
    sp = p.add_subparsers(dest="cmd", required=True)
    x = sp.add_parser("info"); x.add_argument("video"); x.set_defaults(f=cmd_info)
    x = sp.add_parser("silencios"); x.add_argument("video")
    x.add_argument("--min", type=float, default=0.6); x.add_argument("--db", type=float, default=-35)
    x.set_defaults(f=cmd_silencios)
    x = sp.add_parser("cortar"); x.add_argument("video"); x.add_argument("plano"); x.add_argument("saida")
    x.add_argument("--vertical", action="store_true"); x.add_argument("--sem-audio-norm", action="store_true")
    x.set_defaults(f=cmd_cortar)
    x = sp.add_parser("legendas"); x.add_argument("srt"); x.add_argument("plano"); x.add_argument("saida")
    x.set_defaults(f=cmd_legendas)
    x = sp.add_parser("queimar"); x.add_argument("video"); x.add_argument("srt"); x.add_argument("saida")
    x.add_argument("--cor", default="FFFFFF"); x.add_argument("--tamanho", type=int, default=14)
    x.set_defaults(f=cmd_queimar)
    x = sp.add_parser("quadros"); x.add_argument("video"); x.add_argument("pasta"); x.set_defaults(f=cmd_quadros)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
