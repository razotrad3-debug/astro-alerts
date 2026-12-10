from PIL import Image, ImageDraw, ImageFilter
import math, random
S=2048; W=S
img=Image.new("RGB",(S,S))
# fond : dégradé radial nuit profonde
px=img.load()
for y in range(S):
    for x in range(S):
        d=math.hypot(x-S*0.5,y-S*0.38)/(S*0.75)
        t=min(1,d)
        px[x,y]=(int(24*(1-t)+6*t),int(30*(1-t)+8*t),int(62*(1-t)+18*t))
d=ImageDraw.Draw(img,"RGBA")
random.seed(7)
for _ in range(140):  # étoiles
    x,y=random.randint(0,S),random.randint(0,int(S*0.62)); r=random.choice([2,3,3,4,6])
    d.ellipse([x-r,y-r,x+r,y+r],fill=(255,255,255,random.randint(60,200)))
# orbite
d.ellipse([S*0.14,S*0.28,S*0.86,S*0.72],outline=(120,140,255,70),width=10)
# bougies montantes
G=(38,214,140); R=(240,72,90)
bougies=[(0.27,0.70,0.62,R),(0.36,0.64,0.55,G),(0.45,0.60,0.52,R),(0.54,0.55,0.43,G),(0.63,0.47,0.38,G),(0.72,0.39,0.29,G)]
lueur=Image.new("RGBA",(S,S),(0,0,0,0)); lg=ImageDraw.Draw(lueur)
for cx,bas,haut,c in bougies:
    x=cx*S; w=S*0.055
    top,bot=min(bas,haut)*S,max(bas,haut)*S
    lg.rectangle([x-w,top-60,x+w,bot+60],fill=c+(120,))
lueur=lueur.filter(ImageFilter.GaussianBlur(60)); img.paste(lueur,(0,0),lueur)
d=ImageDraw.Draw(img,"RGBA")
for cx,bas,haut,c in bougies:
    x=cx*S; w=S*0.035
    top,bot=min(bas,haut)*S,max(bas,haut)*S
    d.line([x,top-S*0.05,x,bot+S*0.05],fill=c,width=16)
    d.rounded_rectangle([x-w,top,x+w,bot],radius=18,fill=c)
# ligne de tendance + étoile au sommet
pts=[(0.22*S,0.80*S),(0.40*S,0.70*S),(0.55*S,0.62*S),(0.72*S,0.27*S)]
d.line(pts,fill=(255,255,255,230),width=22,joint="curve")
cx,cy,r1,r2=0.72*S,0.27*S,S*0.075,S*0.03
star=[(cx+(r1 if i%2==0 else r2)*math.sin(i*math.pi/4),cy-(r1 if i%2==0 else r2)*math.cos(i*math.pi/4)) for i in range(8)]
glow=Image.new("RGBA",(S,S),(0,0,0,0)); ImageDraw.Draw(glow).ellipse([cx-r1*1.6,cy-r1*1.6,cx+r1*1.6,cy+r1*1.6],fill=(255,220,120,170))
glow=glow.filter(ImageFilter.GaussianBlur(50)); img.paste(glow,(0,0),glow)
d=ImageDraw.Draw(img,"RGBA"); d.polygon(star,fill=(255,236,170))
img.resize((640,640),Image.LANCZOS).save("icone_groupe.png")
