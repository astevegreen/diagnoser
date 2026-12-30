"""Page addresses as a reader would write them, turned into the ones the app uses (`diagnoser.address`)."""

import re

from diagnoser.address import code


def at(url: str) -> str:
    """`/trends/pa/4548-4.html`, `/trends/pa/vital/pulse-home.html`, `/diaries/pa/sleep`, `diary=sleep` or `reading=pulse`, with the
    code in the word's place. Any other text stays as it is."""
    url = re.sub(r"(/trends/\w+/)(\d+-\d)(?=\.html)", lambda m: m[1] + code("lab", m[2]), url)
    url = re.sub(r"(/trends/\w+/)(vital|scan|diary)/([\w-]+)(?=\.html)", lambda m: f"{m[1]}{m[2]}/{code(m[2], m[3])}", url)
    url = re.sub(r"(/diaries/\w+/)([a-z]+)", lambda m: m[1] + code("diary", m[2]), url)
    url = re.sub(r"\bdiary=([a-z]+)", lambda m: "diary=" + code("diary", m[1]), url)
    return re.sub(r"\breading=([a-z-]+)", lambda m: "reading=" + code("sign", m[1]), url)
