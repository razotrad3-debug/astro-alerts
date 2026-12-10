# Icône du groupe : noir et blanc, bougies montantes + ligne de tendance, sans décor.
from PIL import Image, ImageDraw
S = 2048
img = Image.new("RGB", (S, S), (10, 10, 10))
d = ImageDraw.Draw(img)
W = (245, 245, 245)
# (centre x, ouverture, clôture) en fraction ; pleine = haussière, contour = baissière
bougies = [(0.27, 0.70, 0.62), (0.36, 0.64, 0.55), (0.45, 0.52, 0.60), (0.54, 0.55, 0.43), (0.63, 0.47, 0.38), (0.72, 0.39, 0.27)]
for cx, o, c in bougies:
    x = cx * S; w = S * 0.034
    top, bot = min(o, c) * S, max(o, c) * S
    d.line([x, top - S * 0.05, x, bot + S * 0.05], fill=W, width=18)
    if c < o:   # haussière : pleine
        d.rounded_rectangle([x - w, top, x + w, bot], radius=14, fill=W)
    else:       # baissière : contour
        d.rounded_rectangle([x - w, top, x + w, bot], radius=14, fill=(10, 10, 10), outline=W, width=18)
img.resize((640, 640), Image.LANCZOS).save("icone_groupe.png")
