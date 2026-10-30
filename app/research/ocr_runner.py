from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path

from PIL import Image
from tesserocr import OEM, PSM, PyTessBaseAPI


def main() -> None:
    tessdata_dir = Path(sys.argv[1])
    with Image.open(BytesIO(sys.stdin.buffer.read())) as image:
        with PyTessBaseAPI(
            path=str(tessdata_dir),
            lang="kor+eng",
            oem=OEM.LSTM_ONLY,
            psm=PSM.SINGLE_BLOCK,
        ) as api:
            api.SetImage(image)
            sys.stdout.buffer.write(api.GetUTF8Text().encode("utf-8"))


if __name__ == "__main__":
    main()
