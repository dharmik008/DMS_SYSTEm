"""
train.py  -  AI model ko APNI photos par aur sikhao (fine-tune).  Asli "perfect" result ka yahi tareeka hai.

Kab chahiye: jab koi dent / bumper damage model nahi pakadta, ya tadka / reflection ko dent bata deta hai.

Kaise:
  1. 100-300 photos lo: dent, bumper damage, scratch... AUR kuch bina damage wali (tadka / reflection wali bhi).
  2. Roboflow (roboflow.com, free) ya CVAT par har damage par box banao. Category ke naam EXACT yahi rakho:
        dent, scratch, crack, shattered_glass, broken_lamp, flat_tire
     Bina damage wali photo par koi box mat banao (model seekhega ki reflection damage nahi hai).
  3. "YOLOv8" format me export karo, folder ko yahan `dataset/` naam se rakho (andar data.yaml hona chahiye).
  4. Chalao (Caryanams project folder se):   python -m detection_model.train
     (GPU ho to bahut tez. CPU par 100 photos ~1-3 ghante.)
  5. Naya model `models/best.pt` me apne aap copy ho jata hai (purana `models/best_old.pt` me bach jata hai).
     App restart karo aur "Re-analyze everything" dabao.
"""
import shutil
import sys
from pathlib import Path

from . import config

DATA = Path(__file__).parent / "dataset" / "data.yaml"
EPOCHS = int(sys.argv[1]) if len(sys.argv) > 1 else 60


def main():
    if not DATA.exists():
        sys.exit(f"dataset nahi mila: {DATA}\nUpar likhe steps 1-3 karo (Roboflow se YOLOv8 export -> dataset/ folder).")
    from ultralytics import YOLO
    model = YOLO(str(config.MODEL_PATH))           # aapke purane model se shuru (scratch se nahi)
    result = model.train(
        data=str(DATA), epochs=EPOCHS, imgsz=config.IMAGE_SIZE, device=config.DEVICE,
        patience=15, project=str(Path(__file__).parent / "runs"), name="finetune", exist_ok=True,
        # reflection / tadka ke against: rang aur roshni badal-badal ke sikhao
        hsv_v=0.5, hsv_s=0.6, fliplr=0.5, degrees=5, scale=0.4,
    )
    best = Path(result.save_dir) / "weights" / "best.pt"
    if not best.exists():
        sys.exit("Training khatam par best.pt nahi bana. Upar ka error dekho.")
    old = config.MODEL_PATH.with_name("best_old.pt")
    if not old.exists():
        shutil.copy2(config.MODEL_PATH, old)
    shutil.copy2(best, config.MODEL_PATH)
    print(f"\nNaya model taiyar: {config.MODEL_PATH}   (purana: {old})")
    print("App restart karo aur 'Re-analyze everything' dabao.")


if __name__ == "__main__":
    main()
