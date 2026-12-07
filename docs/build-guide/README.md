<!-- Generated from Ben's Obsidian draft (robot-head-project/An Animatronic Hello World.md) by publish_guide.py. Edit the draft, not this file: changes here are refused at the next publish. sha256:059f41ba7e31011b -->
# An Animatronic Hello World

> This guide is also a post on [Cyber Omelette](https://cyber-omelette.com/posts/an-animatronic-hello-world.html),
> with an overlay showing which parts were written by a human and which by AI.

I like robots, and had a great excuse to build an uncanny-valley robotic [Jeff Probst](https://cyber-omelette.com/posts/building-robotic-jeff-probst.html) in 2025 for a gameshow with friends. It took me many many iterations to get the eyes, arm, and mouth mechanisms working (not to mention voice and personality).  When I started the project, I was surprised there wasn't some existing Chuck E. Cheese [/r/shittyrobots](https://www.reddit.com/r/shittyrobots/) version of this project to start from, so have been slowly working toward building that myself.

<p align="center"><a href="jeffbot-original.jpg"><img src="jeffbot-original.jpg" width="450" alt="jeffbot original"></a></p>

To turn JeffBot into a shareable project, the first goal was making him out of 3d printed parts, rather than wood and whatever I could find. The second goal was moving to a server client model, to make it a bit more scalable and much easier to set up. JeffBot was built for a nearly-offline case, but that makes it much more complex and will almost never be needed for community projects.

Moving to server driven actions also unlocks another dream. Since an Alexa hackathon in 2017, I have yearned for a troupe of robot pals to act out plays with and perform for me. I can't articulate why that idea amuses me, but it likely comes from the magical moment animatronics transition from machines, to things that actually feel a bit alive. Sometimes, just randomizing a flapping panel is all our brain needs to believe it's a jaw. Finding the minimal coordination needed for this is quite fascinating for me, and I've been curious if the bar goes down or up for groups of shitty robots.

Heres a good idea of how it went:

<p align="center"><a href="https://youtu.be/KDMqT96bWl0"><img src="../media/egg-town-demo-poster.jpg" width="640" alt="Egg Town demo (click to watch on YouTube)"></a></p>

## What this project contains

The full project is a group of animatronic characters, interacting with spoken language via a server, and collaborating in their responses. It's made up of subprojects however, that may be useful on their own:
1. The Robot Mechanisms: The 3d models alone demonstrate some absurdly simple robotic mechanisms for animatronics. Lots of room to experiment and modify!
2. The Client/Server Relationship: Treating the heads as a thin client, talking to a smart server, matches the Voice Assistant architectures behind Alexa and Google Home. This project shares an interface to control connected mechanical devices that are listening and reacting.
3. The Robot Brains: Also hosted on the server, is the orchestration logic to listen, decide who/when/what to respond, and several optimizations for this goal. There is speech detection, text-to-speech caching, filler phrases to hide latency, and more. This alone could be the starting point for your own personal assistant.

If I did a good job writing this guide, and building this project, you should be free to pick and choose any of these components. My goal is to save dear readers time in building their own animatronic friends, to bring more silliness and building for the sake of it into the world. The best case scenario is, some of you contribute back, and I get some cool new capabilities for my robots too!

## AI Usage Disclosure

In the modern era, there are mixed camps when it comes to building with AI. In my experience, it makes a much wider scope do-able with one builder. It also makes some of the accomplishments feel hollow, and some of the old joy of problem solving has sadly vanished. But AI has unlocked a breadth of new possibilities as well.  So while I *can* do most of this project by hand, I have had AI assistance many steps along the way as well.

So I thought I'd track meticulously how this project was completed. So on the [Cyber Omelette version of this post](https://cyber-omelette.com/posts/an-animatronic-hello-world.html), I have added an overlay showing what is entirely human, AI/Human collaboration, and purely AI. This will reveal insights into where I leaned on machines, and where I spent the most time thinking. I also have a companion post [Human vs AI](https://cyber-omelette.com/posts/an-animatronic-hello-world-who-made-what.html)  (AI generated) breaking down in more detail the ratios and types of collaborations, with examples from my conversations while building.

I am **very** curious to see how transparency in this regard goes. Running a second project like this against my other already-pointless-and-time-consuming projects is also a great example of how AI lets us do more. I lose the thrill of coding this by hand, but the project does get bigger and more ambitious.

But enough on that endless discussion... let's get to the real deal!

# Building Your First Animatronic Friend
## 1. Print and Assemble the Head

The models for this are hosted on [Thingiverse](https://www.thingiverse.com/thing:7441561/files) and maybe more to come. It consists of a few key pieces:
1. The main body. This is the largest print, with slots for the servos, and some misc things you can attach a speaker or PCB to.
2. The Jaw. A claw hinge that snaps onto the main body.
3. The Eye Roll. The pictures of the eyes get taped on here.
4. The Claws. These two claws go on either side of the eye roll, and one gets screwed or glued to the servo horn.

<p align="center"><a href="build-parts-laid-out.jpg"><img src="build-parts-laid-out.jpg" width="400" alt="build parts laid out"></a></p>

1. Screw the servo horn onto the claw with the servo horn inlay (you may need to pry with a knife after printing)

<p align="center"><a href="build-01-claw-and-servo-horn.jpg"><img src="build-01-claw-and-servo-horn.jpg" width="400" alt="build 01 claw and servo horn"></a></p>

2. Fit the eye servo to the claw.

<p align="center"><a href="build-02-servo-on-claw.jpg"><img src="build-02-servo-on-claw.jpg" width="400" alt="build 02 servo on claw"></a></p>

3. Slide the servo and claw into one end of the eye roll. The second claw goes in the other end as the idler.

<p align="center"><a href="build-03-servo-into-eye-roll.jpg"><img src="build-03-servo-into-eye-roll.jpg" width="400" alt="build 03 servo into eye roll"></a></p>

4. On the main body, the two uprights take yellow caps that hold the roll in place.

<p align="center"><a href="build-04-chassis-with-caps.jpg"><img src="build-04-chassis-with-caps.jpg" width="400" alt="build 04 chassis with caps"></a></p>

5. Drop the roll into the uprights, manoeuvring the servo into its slot first, and then snapping in the axle side

<p align="center"><a href="build-05-cap-clips-on.jpg"><img src="build-05-cap-clips-on.jpg" width="400" alt="build 05 cap clips on"></a></p>

<p align="center"><a href="build-06-eye-roll-mounted.jpg"><img src="build-06-eye-roll-mounted.jpg" width="400" alt="build 06 eye roll mounted"></a></p>

6. Place the jaw servo into the slot in the middle of the base.

<p align="center"><a href="build-07-jaw-servo.jpg"><img src="build-07-jaw-servo.jpg" width="400" alt="build 07 jaw servo"></a></p>

7. Snap the jaw plate hinge into the axle in front of the supports.

<p align="center"><a href="build-08-jaw-plate.jpg"><img src="build-08-jaw-plate.jpg" width="400" alt="build 08 jaw plate"></a></p>

8. Cut a piece of stiff wire, and link the jaw servo's horn to the tab on the jaw plate, so the plate drops when the servo turns.

<p align="center"><a href="build-09-jaw-wire-linkage.jpg"><img src="build-09-jaw-wire-linkage.jpg" width="400" alt="build 09 jaw wire linkage"></a></p>

9. Print your character from the server (see [Creating your First Character](#creating-your-first-character)), cut along the dotted lines, and glue the face onto the face plate and the jaw onto the jaw flap.

<p align="center"><a href="face-01-printed-sheets.jpg"><img src="face-01-printed-sheets.jpg" width="400" alt="face 01 printed sheets"></a></p>

10. Before glueing the eye strip, wrap it onto the eye roll and spin the eye-roll servo by hand while it's assembled. Make sure the eye expressions map to the extreme ends of the servo's range of motion (you calibrate this further in the server).

<p align="center"><a href="face-02-assembled.jpg"><img src="face-02-assembled.jpg" width="400" alt="face 02 assembled"></a></p>

## 2. Connecting to a Microcontroller

I started this project with a Raspberry Pi, and then moved to an M5 Atom stack with a speaker soldered on. From there, I got a custom PCB printed, which was my final form for the heads. The board files are now in the repo, and I'm gauging interest in a bulk run (see [Getting a Board](#getting-a-board)). But since not everyone wants to order a PCB, I am also sharing the steps to hack your M5 Atom stack, in addition to the custom PCB path.

### 2a. Off-The-Shelf Atom Micro

I really like the [M5Stack Atom](https://www.mouser.ca/c/?m=M5Stack&series=ATOM) microcontroller, as it comes with a speaker and mic already onboard. It's ESP based as well, with a few GPIO inputs. The main challenge though, is the speaker is just too quiet.

I got around this by opening up the Atom, cutting off the existing speaker wires, and just attaching a new louder speaker. The setup goes something like this:

The parts you will need are:
1. M5Stack Atom Echo ([C008-C](https://www.mouser.com/ProductDetail/170-C008-C), Mouser 170-C008-C)
2. USB 5v Power Supply: I used a [WeeFancy 10,000 mAh battery pack](https://link.amazon/B07f5gMaw), so the head runs without a wall plug
3. USB-C breakout boards, to tap 5V and GND off the supply ([10-pack](https://link.amazon/B04GmdgMZ))
4. Speaker, 4 Ohm 3 Watt: the [Adafruit 1314](https://www.adafruit.com/product/1314) (3", Mouser 485-1314), or the smaller [PATIKIL minis](https://link.amazon/B0gy6Bvu4) (4-pack)
5. Soldering Iron, some spare wires

<details><summary><strong>Upgrading the Speaker</strong></summary>

If you open the Atom up, you'll see the speaker wires quite obviously. Simply pull those off, and solder on two new wires off the positive and negative terminals:

<p align="center"><a href="atom-echo-speaker-wires-soldered.jpg"><img src="atom-echo-speaker-wires-soldered.jpg" width="400" alt="atom echo speaker wires soldered"></a></p>

Then connecting these new extended wires to your 4 Ohm speaker will give much louder sound!

<p align="center"><a href="wiring-atom-echo-speaker-usb-c.jpg"><img src="wiring-atom-echo-speaker-usb-c.jpg" width="400" alt="wiring atom echo speaker usb c"></a></p>

</details>

<details><summary><strong>Connecting the Power</strong></summary>

Because the ESP32 doesn't output enough power on its own, you'll want to get an external power supply. I found a USB one that allows a single input however, with multiple devices powered. Using a USB-C breakout board, solder two wires to its VBUS (5V) and GND pads. These can then be plugged into the 5V and GND pins on the Atom.  The servos should also take their power directly from the USB power supply, rather than the Atom Pins. I do this by using a small breadboard with the direct USB power POS and GND. Servo power is pulled from the breadboard.

<p align="center"><a href="wiring-diagram-atom-echo.jpg"><img src="wiring-diagram-atom-echo.jpg" width="600" alt="wiring diagram atom echo"></a></p>

<p align="center"><a href="wiring-breadboard-power.jpg"><img src="wiring-breadboard-power.jpg" width="400" alt="wiring breadboard power"></a></p>

Sharing the same power supply means you get a common ground for the servos, and the Atom as well, which is needed for a clean servo signal. If you're finding noise or restarts as well, you can also add a capacitor across the 5V and GND inputs for the servo power rail. I only did this on my Pumpkin robot however (see the [demo below](#multiple-heads-multiple-robot-mechanisms)), and didn't need it for the 3d printed ones. The custom board has a 470 µF one built in too, so gets taken care of automatically.

</details>

<details><summary><strong>Connecting the Motors</strong></summary>

To connect the motors, you simply need to find the right pins to match your firmware. If you follow what is in my repo, you'll want the eyes on **G25** and the mouth on **G21**.

Each SG90 has three wires:

| Servo wire | Goes to |
| --- | --- |
| Orange (signal) | G21 for the jaw, G25 for the eyes |
| Red (5V) | 5V from your supply |
| Brown (ground) | GND, shared with the Atom |

A few gotchas I hit along the way:
- **Don't borrow the audio pins.** G19, G22, G23 and G33 run the Atom Echo's mic and speaker, using those can mess with the playback and speaker outputs, so should be avoided.
- **The Grove port works too.** It has 5V, GND and two more pins, which is handy if you'd rather not solder to the header. I soldered dupont wires onto the end of a Grove extension cable in the [Pumpkin version](#multiple-heads-multiple-robot-mechanisms) of this.
- **Don't worry about exact servo angles.** - I leave the servo horn roughly in the middle, and on the SG90s just feel by hand it has some range. Both the mouth and eyes can be calibrated after install, or adjusted if needed pretty easily.

</details>

<details><summary><strong>Installing the Firmware</strong></summary>

For the firmware, I kept the instructions as minimal as possible. I want my server to do the thinking, so the microcontrollers focus on simply streaming audio to the server, playing audio back from the server, and driving the motors from the server.

Once flashed, you should see a "Robo Head Setup" wifi network appear as well. This lets you connect the device to your own wifi, and send local-network commands instead of USB. There is also a field to connect to a server, so if you host an instance of my medusa server, you should update the server field accordingly.
The status LED tells you where it's at:

| Colour | Meaning |
| --- | --- |
| Yellow | Wi-Fi setup hotspot is open |
| Red | Joining Wi-Fi |
| Orange | On Wi-Fi, looking for the server |
| Green | Connected; talk to it |
| Purple | Updating over Wi-Fi |

**Flashing**
The M5Stack Firmware can be found under the `firmware/atom` folder in my [Egg Town Animatronics repo](https://github.com/benrules2/Egg-Town-Animatronics). I like to use VSCode with the PlatformIO extension to flash the device. To flash it, install [PlatformIO](https://platformio.org/install) (the VS Code extension is easiest), then:

```bash
git clone https://github.com/benrules2/Egg-Town-Animatronics.git egg-town-animatronics
cd egg-town-animatronics/firmware
cp .env.example .env   # set ROBOT_HEAD_OTA_PASSWORD to any random string
cd atom
pio run -t upload
```

**First test: the echo server.** Before any AI, check the mic, Wi-Fi and speaker with the starter server. It just repeats what it hears:

```bash
cd egg-town-animatronics/server/starter
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python server.py --echo
```

The head finds it on your network by itself. When the LED goes green, say something and it should say it back. If it's stuck on orange, check the head and the computer are on the same network (on macOS, allow Python through the firewall when asked).

</details>

<details><summary><strong>Extras: Wi-Fi Updates and Command Line</strong></summary>

**Updates over Wi-Fi**
After the first USB flash you never need to plug it in again. From `firmware/atom`: each head names itself `robo-head-` plus the last four characters of its MAC address (printed on the serial log at boot):

```bash
pio run -e ota -t upload --upload-port robo-head-xxxx.local
```

**Sending it commands from the command line**
The head doesn't take commands directly. It only talks to the server, and the server has a small HTTP API on port 8080. These commands need the full server (`server/medusa`, more on that in the next part). The starter server above doesn't have this API. With it running, you can make a head talk from any terminal on your network:

```bash
# list the heads the server knows about (the "id" is each head's MAC)
curl http://<server-ip>:8080/api/state

# make every head say something
curl -X POST http://<server-ip>:8080/api/say -d '{"text": "Hello world, I am a robot head"}'

# just one head, or all of them at once in unison
curl -X POST http://<server-ip>:8080/api/say -d '{"text": "Only me", "head": "<id>"}'
curl -X POST http://<server-ip>:8080/api/say -d '{"text": "We are one", "together": true}'

# everyone stop talking
curl -X POST http://<server-ip>:8080/api/stop -d '{}'
```

</details>

### 2b. Custom PCB Board

To make my life easier, I decided to try my hand at a custom PCB order. I wanted something with USB power supply onboard that could power the servos and an ESP32. I also wanted a mic, and speaker output, and had the opportunity to include a capacitor (470 µF) on the power rail to smooth out the servo power.

It's all the pieces used in the "off-the-shelf" version, but baked into one board. What I love about it is there is a single input for power, four slots for servos with enough current to drive them, as well as a mic and powerful speaker output built in. It's also got a full ESP32 with all the headers to go with it, so extending with more LEDs / sensors / etc is very doable.

It's also a bit beefier in terms of ram than the ESP-pico, with 8MB of PSRAM available vs none on the Atom's ESP32-PICO (it only has about 520 KB of built-in RAM). That gives more space for more on-device buffering and streaming, changing the math on interacting with the server when internet is sketch.

<p align="center"><a href="echo-s3-custom-board.jpg"><img src="echo-s3-custom-board.jpg" width="400" alt="echo s3 custom board"></a></p>

Here is how I wire into this custom PCB:

| | Atom Echo | Custom board |
| --- | --- | --- |
| Jaw servo | G21 | J4 (GPIO10) |
| Eye servo | G25 | J5 (GPIO11) |
| Spare servo headers | none | J6 and J7 |
| Power | Atom's USB + external 5V for the servos | One 5V / 3A USB-C supply |
| Speaker | Soldered onto the Atom's speaker pads | Plugs into J2 (SPK) |

Each servo header has three pins, marked on the board: **G** (ground, brown wire) nearest the J label, then **+** (5V, red), then **S** (signal, orange). The firmware calls J4 to J7 "S1" to "S4".

<p align="center"><a href="wiring-diagram-echo-s3.jpg"><img src="wiring-diagram-echo-s3.jpg" width="600" alt="wiring diagram echo s3"></a></p>

<p align="center"><a href="custom-board-wired-in-head.jpg"><img src="custom-board-wired-in-head.jpg" width="400" alt="custom board wired in head"></a></p>

#### Getting a Board

I'm collecting interest on a bulk run of these boards, so if you want one please fill out the [interest form](https://docs.google.com/forms/d/e/1FAIpQLSf1oQISc4A6ok8PYgnak2ydWfCsZbL1rQXrDIhA1WcpGZMKwQ/viewform) and I'll be in touch if it goes ahead. I'm also sharing the [Gerber files](https://github.com/benrules2/Egg-Town-Animatronics/blob/main/hardware/echo-s3/echo-s3_gerbers.zip) in the repo, which I used to place my order with JLCPCB. So if you want to order your own, go right ahead. The [echo-s3 folder](https://github.com/benrules2/Egg-Town-Animatronics/tree/main/hardware/echo-s3) has the ordering steps and the full pin map. My last run from JLCPCB was $35.83 CAD for 5 boards, shipping included. The board files are CC BY-NC-SA 4.0, so build and remix away, just please don't become a commercial juggernaut and laugh at me from your yacht of animatronic friends.

<details><summary><strong>Custom Board Firmware</strong></summary>

Similar to the M5Stack Atom, for the custom board I recommend VSCode with the PlatformIO extension. To flash it, install [PlatformIO](https://platformio.org/install) (the VS Code extension is easiest), then run the following while connected to the board's USB port (note the `/s3` directory):

```bash
git clone https://github.com/benrules2/Egg-Town-Animatronics.git egg-town-animatronics
cd egg-town-animatronics/firmware
cp .env.example .env   # set ROBOT_HEAD_OTA_PASSWORD to any random string
cd s3
pio run -t upload
```

The echo server test from 2a works the same way here, and is a good first check.

</details>

<details><summary><strong>Wifi Setup</strong></summary>

Wifi setup for the custom board is on by default when no network is known, or can be toggled by pressing the BOOT button for 1s within the first 3s of power up. The LED will turn yellow when in pairing mode.

</details>

<details><summary><strong>Special Note on Mic Levels</strong></summary>

 The mic onboard this device auto calibrates the levels when you first speak. If your head can't hear anything you say, you may need to adjust the MIC_SHIFT in `s3/src/config.h`. This has always worked out-of-the-box for me, but rooms with very different acoustics may still need adjusting.

</details>

# Creating your First Character

### By Hand

So you've probably spotted how this will work. The face plate takes a picture of a face. The jaw flap gets a printed picture of the jaw. The eye-roll is perhaps the most mysterious, but this gets 3 different eye expressions at various rotations of the roll.

Talking -> Jaw Flapping
Blinking -> Spinning the Eyes to a new expression
Speaking -> Streaming Audio to the head

### Through the Server

To start your server, checkout the repo, and navigate to the `egg-town-animatronics/server/medusa` directory. In there, you'll find a `run.sh` script, which creates a python `.venv` environment, makes a copy of the `.env` file for your local system, and asks for an [OpenRouter](https://openrouter.ai/workspaces/default/keys) or [Cohere](https://dashboard.cohere.com/welcome/register) API Key. If keys are not set, you will also be prompted in the browser for this, so it is ok to delay this step.

```
git clone https://github.com/benrules2/Egg-Town-Animatronics.git egg-town-animatronics
cd egg-town-animatronics/server/medusa
./run.sh
```

If all goes well, you will see:

```
10:28:12 server listening on 0.0.0.0:8765
10:28:12 listening on ws://0.0.0.0:8765/ws
10:28:12 config page at http://localhost:8080 (this computer only; --web-host 0.0.0.0 opens it to the LAN)
10:28:12   virtual heads on the stage at http://localhost:8080/stage
10:28:13 advertising _robohead._tcp at 192.168.0.36:8765

  Medusa is ready: http://localhost:8080
```

Now it is time to open http://localhost:8080 and start creating a character.

### Creating a Character via UI

With your server running, the home page will look something like the image below. To create a Character, just navigate to the Characters tab, and follow the steps.

The creation flow goes something like this:
1. Name your character, and describe their personality. This becomes context for the AI calls when you are conversing.
2. Create a voice. This can be from a file upload, recording from the microphone, or prompt. "Text-to-speech" is powered by OmniVoice.
3. Upload or take a photo, which will make the face of your character (*requires OpenRouter key)
	1. Once your image is captured, an OpenRouter call will remove the background
	2. Drag the window to match the eyes
	3. Generate Expressions (this maps to the "eye roll" [STL file on Thingiverse](https://www.thingiverse.com/thing:7441561/files))
	4. Adjust the mouth slider to fit the animated virtual personality
	5. Save Character

<p align="center"><a href="character-steps.jpg"><img src="character-steps.jpg" width="400" alt="character steps"></a></p>

## Connecting to the Server

So you have a head flashed and a server running. If you followed the build steps already, and flashed your robot head, then there is a good chance it simply starts working with no further setup! Now would be a good time to reboot or power on the robot itself.

If you saw this line when you started the server, you are set:

```
advertising _robohead._tcp at <IP_ADDRESS>:8765
```

Under the hood, the head tries three things, in this order:
1. A fixed server address, if you typed one in on the setup page
2. Any server it can find on your network (the default, and what I use at home)
3. A tunnel host, if nothing turned up on your network after 15 seconds

### Away from Home

My heads can also reach my server when they leave the house, through a [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/). This is totally optional, and needs a domain on Cloudflare, so skip it unless you want a head that works at a friend's place (or you are running the server on WSL2, which doesn't pass the announcement through).

Rather than write out all the instructions here, I would recommend connecting to your favourite coding buddy agent, and just pointing them at the egg-town-animatronics repo, and Cloudflare Tunnel.
### Customizations

There's a LOT of stuff in this project, and all of it is meant to be pulled apart. Here's where I'd start with each piece:

1. **DIY Voice Assistant**: This basically re-builds Alexa, but with generative models as the orchestrator. If you wanted a personal assistant, just don't build the robot stuff! Even the stage at http://localhost:8080/stage lets you talk to a character through your computer's mic and speaker. Add some MCPs, and you could be controlling your timers/alarms/calendars and beyond.
2. **Orchestration Backend**: Keep the hardware, and write your own backend. The `server/starter` folder is the place to begin: fill in three classes in `my_pipeline.py` (speech-to-text, the brain, and text-to-speech) and it handles talking to the heads for you. The full protocol is in `docs/server-spec.md` if you'd rather start from scratch. There are an infinite number of ways to drive a connected animatronic device, so this could enable some interesting new behaviours.
3. **Animatronics Baseline**: I was trying to make the simplest possible animated thing. Instead of blinking for example, you could be changing the sky of a panorama. The jaw motion could be adapted to move waves back and forth for a puppet show. The basic building blocks of coordinated servo motion are there, and the world is your oyster.

If you do something really cool, feature branches are very welcome!
## More Demos

### Multiple Heads, Multiple Robot Mechanisms

A great part of this project is that many robots can interact with each other. This was a north star for me, and I was very happy when it came true.

Another cool part is that when the firmware connects to the server, it also advertises what movements are available. So you don't need to use the flappy jaw and eye roll, you can make custom animatronics like the pumpkin picture below, where the eyes are two LED grids instead.

The firmware advertises what can be done with the eyes, and the server decides when to fire those signals.

<p align="center"><a href="halloween-pumpkin.jpg"><img src="halloween-pumpkin.jpg" width="450" alt="halloween pumpkin"></a></p>

So here is a demo of many things at once.... Two characters on the web page "stage", my personal 3d printed head, and the pumpkin. These all work together in "hive mind" mode reciting The Raven as a group. Make sure to catch the closing lines, where they all speak together.

<p align="center"><a href="halloween-raven.mp4"><img src="halloween-raven-poster.jpg" width="640" alt="halloween raven (click to play)"></a><br><a href="halloween-raven.mp4">▶ Play the video</a></p>

### Comedy Bang Bang

I'm a huge Comedy Bang Bang fan, so when thinking about who the best people to chat with would be, I thought of Scott Aukerman and Paul F Tompkins. In this demo, I fashion myself as one of those "walked in off the street" guests. I added an "interview mode" in my server as well, to pre-load some dialogue and make a presentation you watch rather than live interaction.

<p align="center"><a href="cbb-demo.mp4"><img src="cbb-demo-poster.jpg" width="640" alt="cbb demo (click to play)"></a><br><a href="cbb-demo.mp4">▶ Play the video</a></p>

### Closing Statements

Wow, what a big and long project this has been! At the same time, it's completely pointless, and not especially challenging at any single stage. If anything, I think of it as a testament to not giving up on a project, even when you probably should have. It is unabashedly for its own sake.

As always, I hope you enjoyed this project, learned something, and got a few ideas of your own! If you do build something, I'd love to see it. Share it on the [Egg Town Animatronics GitHub](https://github.com/benrules2/Egg-Town-Animatronics) as a fork, an issue or a pull request.
