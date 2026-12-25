# Piano Atelier

Piano Atelier is a small website that runs on your own computer. It plays MIDI songs with a grand piano sound in your browser and on the self-playing piano.

## Start Piano Atelier

1. On this page, click the green **Code** button, then **Download ZIP**.
2. Unzip the downloaded file. On Windows, right-click it and choose **Extract All**.
3. Open the unzipped folder and double-click the start file for your computer.
   - **Windows:** `Start Piano Atelier (Windows).bat`
   - **Mac:** `Start Piano Atelier (Mac).command`
   - **Linux:** open a terminal in the folder and run `./start.sh`

Piano Atelier opens in your web browser. Keep the small text window open while you use it. Close that window to stop Piano Atelier. If the piano is playing, click **Stop** first. To come back later, double-click the same file again.

The first start needs an internet connection and takes a minute or two. It downloads Python and three small add-ons into the folder. Later starts take a few seconds and work offline.

If Windows warns about the file, click **More info**, then **Run anyway**, or click **Run**. If your Mac says it cannot open the file, click **Done**. Open **System Settings → Privacy & Security**, scroll down and click **Open Anyway**. Then double-click the file again.

## Listen in the browser

Choose a song on the left and press the round play button. The library includes 200 public-domain piano pieces from the [Mutopia Project](https://www.mutopiaproject.org) and *Alle meine Entchen*. Click **Add MIDI file** to add your own `.mid` file.

Your added songs are saved in the `PianoStudio/.local` folder.

## Download more songs

Nine more collections, with about 1 million songs, can be downloaded from their publishers. Click **Download more songs** below the library, or scroll to **More songs**. Click **Download** beside a collection, or **Download all**. The songs appear in the library when the download finishes. If a download stops, or you close Piano Atelier during a download, click **Resume**. Songs already downloaded are kept. PDMX, Lakh MIDI and Aria-MIDI come as one large archive, so they download it again from the start and skip the songs already saved.

The small collections take a minute or two. All nine together download about 7.5 GB and use about 20 GB of disk space. Aria-MIDI alone downloads about 4.8 GB. ASAP, MAESTRO and Aria-MIDI may only be used for non-commercial purposes. See [the song library](PianoStudio/repertoire/README.md) for sizes, licenses and credits.

## Play on the piano

1. Connect the piano's Arduino Mega to the computer with a USB cable.
2. Under **Arduino port**, select the Mega. Click the refresh button if it is missing.
3. Click **Play on piano**. Click **Stop** to stop and release the keys.

**Playback settings** change the speed, the sustain pedal and how hard the keys are struck.

To play several songs in a row, click **+** beside each song in the library, or **Add to queue** for the selected song. The **Piano queue** plays them one after another. **Stop** pauses the queue, and **Play queue** continues it.

### One-time piano setup

The Mega needs the piano firmware once. Install the [Arduino IDE](https://www.arduino.cc/en/software) and open `PianoDriver/PianoDriver.ino`. Select **Arduino Mega or Mega 2560** under **Tools → Board** and click **Upload**.

On Linux, run `sudo usermod -aG dialout $USER` once and log in again so the studio can use the USB port.

## Remove Piano Atelier

Delete the folder. Python and the add-ons are stored inside it in a hidden `.runtime` folder.

## Credits

- Piano sound: Fluid (R3) Yamaha Grand Piano by Frank Wen and contributors, under the MIT license. See [PianoStudio/static/samples](PianoStudio/static/samples).
- Songs: public-domain editions from the [Mutopia Project](https://www.mutopiaproject.org). Downloaded collections keep their publishers' licenses and credits, listed in [the song library](PianoStudio/repertoire/README.md).
- Font: STIX, under the SIL Open Font License. See [PianoStudio/static/fonts](PianoStudio/static/fonts).
- Piano Atelier is released under the [MIT license](LICENSE).
