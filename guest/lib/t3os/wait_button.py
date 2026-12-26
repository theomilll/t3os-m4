import sys
import time

from Xlib import X
from Xlib.display import Display


def main(button):
    mask = {"1": X.Button1Mask, "2": X.Button2Mask, "3": X.Button3Mask}[button]
    display = Display()
    try:
        root = display.screen().root
        while root.query_pointer().mask & mask:
            time.sleep(0.01)
    finally:
        display.close()


if __name__ == "__main__":
    main(sys.argv[1])
