<p align="center"><img src="printframe/data/printframe.svg" width="112" alt=""></p>
<h1 align="center">PrintFrame</h1>
<p align="center">A PDF viewer for Linux that prints exactly the part of a page you frame.
Put an A6 frame anywhere on an A4 page, see the finished sheet in a live
preview, and print it at true size with your printer's own options.</p>


![An A6 frame on an A4 page, with the preview of the printed sheet](docs/screenshot.png)

## Install

You need Linux, Python 3.10 or newer, and CUPS 2.x with a printer set up.
PrintFrame uses Qt for Python (PySide6), PyMuPDF and pycups. The installer
uses the PySide6 and pycups of your distribution if they are installed, and
downloads the rest.

On Arch and its relatives:

```sh
sudo pacman -S --needed pyside6 python-pycups
```

Elsewhere, install your distribution's pycups package (often called
`python3-cups`). Without it pycups is compiled during installation, which
needs a C compiler and the CUPS and Python development headers.

Then, for your user only and without root:

```sh
git clone https://github.com/Nucume/printframe.git
cd printframe
./install.sh
```

This adds the `printframe` command and an app menu entry. To update, run
`git pull` and `./install.sh` again. To remove it, run
`./install.sh --uninstall`. To try it without installing, use
`./run.sh sample/cards.pdf`.

## Use

- **Region**: pick a size (A3–A8, B5/B6, envelopes, Letter, postcards,
  business card…), portrait or landscape (`R`), or *Custom* and drag the edges.
  Drag the frame, or click on the page to put it there. Arrow keys nudge
  1 mm (Shift 10 mm, Alt 0.1 mm). It snaps to the page edges and centre
  (hold Shift to drag freely). *Whole page* prints whole pages.
- **Pages**: this page, all pages, or a range like `1-3, 5`. Each page
  prints the same framed area on its own sheet.
- **Sheet**: the paper list comes from the printer. Paper that is loaded
  right now is marked ●. *Match paper to region size* picks the paper of the
  region's size. If there is none, it uses a custom paper size when the
  printer accepts one, and otherwise the smallest paper the region fits on.
  Scale is actual size, fit, or a percentage. Place the cut-out with the 3×3
  buttons, by typing mm, or by dragging it in the preview. You can add crop
  marks or a cut line.
- **Preview**: shows exactly what will come out. The printer's non-printable
  margin is hatched, and you get a warning when something would be cut off.
- **Printer**: live status and toner/ink levels. Below them are the
  printer's own options, read from CUPS: duplex, quality, resolution (when
  the printer offers more than one), colour, tray, media type, and anything
  else its driver offers under *More printer options*. Copies, collate and
  reverse order are there too. Your choices are remembered per printer. The
  status bar follows the job until it's done, and you can cancel it there.
- **Save as PDF…** writes the same sheets as would print. The output is
  vector, so text stays sharp.

Opens PDF, XPS, EPUB, CBZ, SVG and images (they're converted to PDF).

## Good to know

- PrintFrame has been developed with one printer so far, a colour laser over
  driverless IPP. Others should work, because the options are read from CUPS.
  Reports are welcome.
- Resolution can only be chosen if the printer or its driver offers more than
  one. Driverless queues often report a single value.
- Many printers can't print to the edge of the paper even when they list a
  borderless size.
- Password-protected PDFs can't be opened yet.
- PrintFrame makes no network connections of its own. It only talks to CUPS.
  Settings are stored in `~/.config/PrintFrame`.

## Development

- `printframe/printers.py`: CUPS/IPP (options, paper and margins, status, jobs)
- `printframe/layout.py`: cutting and placing, vector output
- `printframe/views.py`: page view with the frame, sheet preview
- `printframe/app.py`: the window

Run the tests with `pytest` in an environment that has the dependencies.

## License

Copyright (C) 2026 Nucume. PrintFrame is free software under the
[GNU General Public License, version 3](LICENSE), without any warranty.

It uses [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is licensed under
the GNU AGPL 3.0. The two licenses may be combined; the AGPL's terms keep
applying to PyMuPDF.
