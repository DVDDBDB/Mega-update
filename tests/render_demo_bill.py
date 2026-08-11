from PIL import Image, ImageDraw, ImageFont

lines = [
    "HOTEL QA GRAND",
    "Accommodation Bill",
    "Bill No: HQG-2026-0810",
    "Date: 27-08-2026",
    "Guest: Megatronix Vision",
    "Room accommodation: INR 3600.00",
    "GST: INR 648.00",
    "TOTAL AMOUNT PAID: INR 4248.00",
]
image = Image.new("RGB", (1000, 600), "white")
draw = ImageDraw.Draw(image)
font = ImageFont.truetype("/usr/share/fonts/truetype/freefont/FreeSans.ttf", 32)
bold = ImageFont.truetype("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf", 38)
for index, line in enumerate(lines):
    draw.text((55, 45 + index * 62), line, fill="black", font=bold if index in (0, 7) else font)
image.save("/tmp/demo_hotel_bill.png")
print("Created /tmp/demo_hotel_bill.png")
