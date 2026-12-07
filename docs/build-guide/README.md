<!-- Generated from Ben's Obsidian draft (robot-head-project/An Animatronic Hello World.md) by publish_guide.py. Edit the draft, not this file: changes here are refused at the next publish. sha256:f624bb83cfbbb415 -->
# An Animatronic Hello World

> **Work in progress.** This is a draft of a [cyber-omelette](https://github.com/benrules2/cyber-omelette) post, shared early so
> the build can be tested. Expect gaps, TODOs and typos. If a step doesn't work, open an issue.

I like robots, and had a good reason to build one for entertainment and whismy reasons in 2025. His name was JeffBot, and he had eyes, a mouth, and one moving arm. It took me at least 4 iterations to get the eyes, arm, and mouth mechanisms working (not to mention voice and personality), and I always wished there was some easier way to get from zero to one on a *very* bad interactive animatronic robot.

So I kept plugging away on JeffBot; with a goal of making him out of 3d printed parts, rather than wood and whatever I could find. JeffBot was built for nearly zero internet connectivity as well, which made the brain side of things limited by complex laptop hardware. So I also re-worked the software side of things so the speech processing and thinking logic happens on a server. This server can still be a local laptop and disconnected from the internet; but it can also be a centralized server, driving many heads!

Which brings me to my second goal. Ever since I worked on Alexa (2017-2021), I have always wanted very simple robots to act out a play together for me. I can't articualte why that idea amuses me so much, but because I'm always asked, I will try. There is a magical moment with inanimate objects, where a small change in timing, or tone, makes the thing you are interacting with feel alive. With Billy Bass, just tweaking the timing of the jaw movements, was the difference between some semi-alive seeming thing, vs a pure automaton. So if you forced me at gunpoint to explain the robots-acting-out-a-play thing, its probably an experiment in what "feels" soul-like in machines; a question about if many simple machines feel more alive in numbers.

That requires multiple robots. So a second goal was to make this scalable for myself, so I can could connect many robots and make them dance.

## What this project contains

I am happy to say, I pulled off my goal of making this easy to make, with a central server driving many personas at once. This project contains many sub-projects as well. The robot head itself has some simple mechanisms, which on their own bring a "maker" some building blocks to build their first robot.

The next layer up is the Bill-of-Materials for drive the robot. This is the actual motors, power supply, and microcontrollers that I use to power and drive my robots. Along with the firmware code that has been flashed to the components, and the wiring guide. I actually have two flavours of this as well; an the off-the-shelf version with some slightly advanced soldering on an Atomic Echo esp32 board, as well as a custom PCB I had made to make my life easier.

Now we keep going up stack of powering a robot. If all you wanted was a robot head, and a chip to drive it, then you are off to the races with the steps above, and can find our own way to send it auto and movement commands. But I will also share my server that interacts with these robots, the thinking behind the API design, and the onboarding flows.

And last of all, I will share the brain. Each of these robots has its own instructions, actions, and voice. I have built many iterations of a "voice harness" so you can talk to your projects in natural language, and this project shares that logic as well. This is things like pause detection, text-to-speech caching and parameters, filler phrases to hide latency, and more. Basically all the stuff that lets you roll-your-own voice assistant.

If I did a good job writing this guide, and building this project, you should be free to pick and choose any of these components. My goal is to save dear readers time in building their own animatronic friends, to bring more silliness and building for the sake of it in into the world. The best case scenario is, some of you contribute back, and I get some cool new capabilities for my robots too!

## AI Usage Disclosure

I have observed in the maker community, quite a negative reaction to project slop. I have no intention of presenting all of this as 100% elbow grease generated. Even this post will have AI assistance (and if all goes well, maybe I can even do a versioning system that allows visualization of how AI input changed the final post? Will see what I can do, and delete this via AI later if nothing happens).

So here's some disclosure on what was me, and what was AI:

1. First Billy Bass animatronics projects  - no AI at all, didn't exist
2. JeffBot 1.0 - AI coding started existing while I was building this... I wrote the code by hand and designed everything by hand, but would get some LLM assistance on the function level in python (i.e. optimizing a for loop, asking why my servos were jittering and getting advice.)
	1. I even optimized the MLX GPU code for the voice generation, as the Mac implementation of f5tts wasn't quite performant for real-time out of the box
3. Robot Heads (this project needs a better name) - much more collaborate:
	1. The 3d models themselves were done by hand, with 4-5 iterations.
		1. In the final fine tuning phases, used claude to help with the 'horn' clicking into the eye roll, and making it slightly easier to assemble.
			1. (As often as not, these tweaks failed, I'm not sure this was useful)
	2. I moved the Firmware from Raspberry Pi to Atom Echo first, and then an ESP32 later. All of this code was AI generated, with a link to me previously hand-written Raspberry pi logic.
		1. It didn't work well originally as well, so many hours of iterating with the coding agent were logged. This isn't a first pass, and the code itself has been reviewed
	3. The server:
		1. The server code was entirely AI generated, but with context inputs for the multiple voice-harness and JeffBot repos and branches for reference.
			1. During coding, especially on the Voice Processing logic, I was extremely opinionated. Bad things were built around caching. The robot really wasn't good at building its logic. But I iterated on the user-experience level. I would often give technical guidance as well, with instructions for the coding agent I never could have known had I not done this professionally, and as a hobby, for 15 years.

So there is no attempt to pass this project as entirely self-built. But it's also no an out-of-the-box AI product. So you can go in with your eyes open here and choose your own balance.

Now lets get into the real deal!

## Building the Head

The models for this are hosted on [Thingiverse](https://www.thingiverse.com/thing:7441561/files) and maybe more to come. It consists of a few key pieces:
1. The main body. This is the largest print, with slots for the servos, and some misc things you can attach a speaker or PCB too.
2. The Jaw. A claw hinge that snaps onto the main body.
3. The Eyes Roll. The pictures of the eyes get taped on here.
4. The Claws. These two claws go on either side of the eye roll, and one gets screwed or glued to the servo horn.

<a href="build-parts-laid-out.jpg"><img src="build-parts-laid-out.jpg" width="400" alt="build parts laid out"></a>

### Assembly

1. Screw the servo horn onto one of the claws.

<a href="build-01-claw-and-servo-horn.jpg"><img src="build-01-claw-and-servo-horn.jpg" width="400" alt="build 01 claw and servo horn"></a>

2. Fit the eye servo to the claw.

<a href="build-02-servo-on-claw.jpg"><img src="build-02-servo-on-claw.jpg" width="400" alt="build 02 servo on claw"></a>

3. Slide the servo and claw into one end of the eye roll. The second claw goes in the other end as the idler.

<a href="build-03-servo-into-eye-roll.jpg"><img src="build-03-servo-into-eye-roll.jpg" width="400" alt="build 03 servo into eye roll"></a>

4. On the main body, the two uprights take yellow caps that hold the roll in place.

<a href="build-04-chassis-with-caps.jpg"><img src="build-04-chassis-with-caps.jpg" width="400" alt="build 04 chassis with caps"></a>

5. Drop the roll into the uprights, then press the caps on.

<a href="build-05-cap-clips-on.jpg"><img src="build-05-cap-clips-on.jpg" width="400" alt="build 05 cap clips on"></a>

<a href="build-06-eye-roll-mounted.jpg"><img src="build-06-eye-roll-mounted.jpg" width="400" alt="build 06 eye roll mounted"></a>

6. The jaw servo sits in the slot in the middle of the base.

<a href="build-07-jaw-servo.jpg"><img src="build-07-jaw-servo.jpg" width="400" alt="build 07 jaw servo"></a>

7. The jaw plate hinges along the bottom front of the body.

<a href="build-08-jaw-plate.jpg"><img src="build-08-jaw-plate.jpg" width="400" alt="build 08 jaw plate"></a>

8. A bent piece of stiff wire links the jaw servo's horn to the tab on the jaw plate, so the plate drops when the servo turns.

<a href="build-09-jaw-wire-linkage.jpg"><img src="build-09-jaw-wire-linkage.jpg" width="400" alt="build 09 jaw wire linkage"></a>

# Connecting to a Microcontroller

### Off-The-Shelf Atom Micro
I really like the [M5Stack Atom](https://www.mouser.ca/c/?m=M5Stack&series=ATOM) microcontroller, as it comes with a speaker and mic already onboard. It's ESP based as well, with a few GPIO inputs. The main challenge though, is the speaker is just too quiet.

I got around this by opening up the Atom, cutting off the existing speaker wires, and just attaching a new louder speaker. The setup goes something like this:

That parts you will need are:
1. M5Stack Atom Echo ([C008-C](https://www.mouser.com/ProductDetail/170-C008-C), Mouser 170-C008-C)
2. USB 5v Power Supply: I used a [WeeFancy 10,000 mAh battery pack](https://link.amazon/B07f5gMaw), so the head runs without a wall plug
3. USB-C breakout boards, to tap 5V and GND off the supply ([10-pack](https://link.amazon/B04GmdgMZ))
4. Speaker, 4 Ohm 3 Watt: the [Adafruit 1314](https://www.adafruit.com/product/1314) (3", Mouser 485-1314), or the smaller [PATIKIL minis](https://link.amazon/B0gy6Bvu4) (4-pack)
5. Soldering Iron, some spare wires

### Upgrading the Speaker

If you open the Atom up, you'll see the speaker wires quite obviously. Simply pull those off, and solder on two new wires off the positive and negative terminals:

<a href="atom-echo-speaker-wires-soldered.jpg"><img src="atom-echo-speaker-wires-soldered.jpg" width="400" alt="atom echo speaker wires soldered"></a>

Then connecting these new extended wires to you 4 Ohm speaker will give much louder sound!

<a href="wiring-atom-echo-speaker-usb-c.jpg"><img src="wiring-atom-echo-speaker-usb-c.jpg" width="400" alt="wiring atom echo speaker usb c"></a>

### Connecting the Power
Because the ESP32 doesnt output enough power on its own, you'll want to get an external power supply. I found a USB one that allows a single input however, with multiple devices powered. Using a USB-C breakout board, solder the servos' red (5V) and brown (GND) wires to its VBUS and GND pads. These can then be plugged into the 5v and GNG pins on the Atom.  The servos should also take their power directly from the USB power supply, rather than the Atom Pins. I do this my using a small breadboard with the direct USB power POS and GND. Servo power is pulled from the breadboard.

<a href="wiring-breadboard-power.jpg"><img src="wiring-breadboard-power.jpg" width="400" alt="wiring breadboard power"></a>

Sharing the same power supply means you get a common ground for the servos, and the Atom as well, which is needed for a clean servo signal. If you're finding noise or restarts as well, you can also add a capacity across the 5V and GND inputs for the server power rail. I only did this on my Pumpkin robot however, and didn't need it for the 3d printed ones. The custom board has a 470 µF one built in too, so gets taken care of automatically.

# Connecting the Motors

To connect the motors, you simply need to find the right pins to match your firmware. If you follow what is in my repo, you'll want the eyes on **G25** and the mouth on **G21**.

Each SG90 has three wires:

| Servo wire | Goes to |
| --- | --- |
| Orange (signal) | G21 for the jaw, G25 for the eyes |
| Red (5V) | 5V from your supply |
| Brown (ground) | GND, shared with the Atom |

A few gotchas I hit along the way:
- **Don't borrow the audio pins.** G19, G22, G23 and G33 run the Atom Echo's mic and speaker, using those can mess with the playback and speaker outputs, so should be avoided.
- **The Grove port works too.** It has 5V, GND and two more pins, which is handy if you'd rather not solder to the header. I soldered dupont wires onto the end of a Grove extension cable in a Pumpkin version of this which I will share layer and link back.
- **Don't worry about exact servo angles.** - I leave the servo horn roughly in the middle, and on the SG90s jsut feel by hand it has some range. Both the mouth and eyes can be calibrated after install, or adjusted if needed pretty easily. .

## Off the Shelf Firmware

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

### Flashing
The M5Stack Firmware can be found under the `firmware/atom` folder in my [Egg Town Animatronics repo](https://github.com/benrules2/Egg-Town-Animatronics). I like to use VSCode with the PlatformIO extension to flash the device. To flash it, connect install [PlatformIO](https://platformio.org/install) (the VS Code extension is easiest), then:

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

**Updates over Wi-Fi.**
After the first USB flash you never need to plug it in again. From `firmware/atom`: each head names itself `robo-head-` plus the last four characters of its MAC address (printed on the serial log at boot):

```bash
pio run -e ota -t upload --upload-port robo-head-xxxx.local
```

**Sending it commands from the command line.**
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

## Custom PCB Board

<a href="echo-s3-custom-board.jpg"><img src="echo-s3-custom-board.jpg" width="400" alt="echo s3 custom board"></a>

To make my life easier, I had my own board made that does it all in one go. It's all the pieces used in the "off-the-shelf" version, but baked into one board. What I love about it is there is a single input for power, four slots for servos with enough current to drive them, as well as a mic and powerful speaker output built in. It's also got a full ESP32 with all the headers to go with it, so extending with more LEDS / Sensors / etc is very doable.

It's also a bit beefier in terms of ram than the ESP-pico, with 8MB of PSRAM available vs none on the Atom's ESP32-PICO (it only has about 520 KB of built-in RAM). That gives more space for more on-device buffering and streaming, changing the math on interacting with the server when internet is sketch.

Here is how I wire into this custom PCB:

| | Atom Echo | Custom board |
| --- | --- | --- |
| Jaw servo | G21 | J4 (GPIO10) |
| Eye servo | G25 | J5 (GPIO11) |
| Spare servo headers | none | J6 and J7 |
| Power | Atom's USB + external 5V for the servos | One 5V / 3A USB-C supply |
| Speaker | Soldered onto the Atom's speaker pads | Plugs into J2 (SPK) |

Each servo header has three pins, marked on the board: **G** (ground, brown wire) nearest the J label, then **+** (5V, red), then **S** (signal, orange). The firmware calls J4 to J7 "S1" to "S4".

<a href="custom-board-wired-in-head.jpg"><img src="custom-board-wired-in-head.jpg" width="400" alt="custom board wired in head"></a>

### Getting a Board

If you want one of your own, the [Gerber files](../../hardware/echo-s3/echo-s3_gerbers.zip) are in the repo, along with the parts list and placement files for JLCPCB assembly. The [echo-s3 folder](../../hardware/echo-s3/) has the ordering steps and the full pin map. My last run from JLCPCB was $35.83 CAD for 5 boards, shipping included. (The board files are CC BY-NC-SA 4.0, so build and remix away, just not for sale.)

If you'd rather not order a batch yourself, I'm thinking about doing a small run. Fill out the [interest form](https://docs.google.com/forms/d/e/1FAIpQLSf1oQISc4A6ok8PYgnak2ydWfCsZbL1rQXrDIhA1WcpGZMKwQ/viewform) and I'll be in touch if it goes ahead.

### Custom Board Firmware

Similar to the M5Stack Atom, for the custom board I recommend VSCode with the PlatformIO extension. To flash it, connect install [PlatformIO](https://platformio.org/install) (the VS Code extension is easiest), then run the following command (note the `/s3` directory) while connected to the board's usb port:

```bash
cd egg-town-animatronics/firmware/s3
pio run -t upload
```

### Wifi Setup
Wifi setup for the custom board is on by default when no network is known, or can be toggled by pressing the BOOT button for 1s within the first 3s of power up. The LED will turn yellow when in pairing mode.

 ### Special Note on Mic Levels
 The mic onboard this device auto calibrates the levels when you first speak. If your head cant hear anything you say, you may need to adjust the MIC_SHIFT in `s3/src/config.h`. This has always worked out-of-the-box for me, but rooms with very different acoustics may still need adjusting.

# Creating your First Character

### By Hand
So you've probably spotted how this will work. The face plate takes a picture of a face. The jaw flap, gets a printed picture of the jaw. The eye-roll is perhaps the most mysterious, but this gets 3 different eye expressions at various rotations of the roll.

Talking -> Jaw Flapping
Blinking -> Spinning the Eyes to a new expression
Speaking -> Streaming Audio to the head

### Through the Server

To start your server, checkout the repo, and navigate to the `egg-town-animatronics/server/medusa` directory. In there, you'll find a `run.sh` script, which creates a python `.venv` environment, makes a copy of the `.env` file for your local system, and an [OpenRouter](https://openrouter.ai/workspaces/default/keys) or [Cohere](https://dashboard.cohere.com/welcome/register) API Key. If keys are not set, you will also be prompted in the browser for this, so it is ok to delay this step.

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

<a href="character-steps.jpg"><img src="character-steps.jpg" width="400" alt="character steps"></a>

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

There's a LOT of stuff in this project. Animatronics, connected microcontrollers, voice processing stack, and a thin client fat backend hosting pattern much like Alexa. What I've shown here is just one version of bringing all these components together!

Theres a lot of re-usable and replacable stuff in here however, so I wanted to call out a few things other people might do with pieces of this repo:

1. **DIY Voice Assistant**: This basically re-builds Alexa, but with generative models as the orchestrator. If you wanted a personal assistant, just don't build the robot stuff! Even the stage at http://localhost:8080/stage lets you talk to a character through your computer's mic and speaker. Add some MCPs, and you could be controlling your timers/alarms/calendars and beyond.
2. **Orchestration Backend**: The server that controls the robots adds quite a bit of orchestration, latency trade offs, character defining, and more. But there are an infinite number of ways to drive an connected animatronic device. Writing the backend but keeping the hardware could enable some interesting new behaviours. The `server/starter` folder is the place to begin: fill in three classes in `my_pipeline.py` (speech-to-text, the brain, and text-to-speech) and it handles talking to the heads for you. The full protocol is in `docs/server-spec.md` if you'd rather start from scratch.
3. **Animatronics Baseline**: I was trying to make the simplest possible animated thing. The mechanisms are flexible, extensible, and most of all, extremely simple. Instead of blinking for example, you could be changing the sky of a panorama. The jaw motion could be adapted to move waves back and forth for a puppet show. The basic building blocks of coordinated servo motion are there, and the world is your oyster. This project gives you a template to let your electronics projects be orchestrated from a server.

People are encouraged to take from this project just the pieces that work. If you do something really cool, it would be great to get some feature branches submitted back too, and build a better platform together.
## Demos

### Multiple Heads, Multiple Robot Mechanisms

A great part of this project is that many robots can interact with each other. This was a north star for me, and I was very happy when it came true.

Another cool part is that when the firmware connects to the server, it also advertises what movements are available. So you dont need to use the flappy jaw and eye roll, you can make custom animatronics like the pumpkin picture below, where the eyes are two LED grids instead.

The firmware advertises what can be done with the eyes, and the server decides when to fire those signals.

<a href="halloween-pumpkin.jpg"><img src="halloween-pumpkin.jpg" width="450" alt="halloween pumpkin"></a>

So here is a demo of many things at once.... Two characters on the web page "stage", my personal 3d printed head, and the pumpkin. These all work together in "hive mind" mode reciting The Raven as a group. Make sure to catch the closing lines, where they all speak together.

<a href="halloween-raven.mp4"><img src="halloween-raven-poster.jpg" width="640" alt="halloween raven (click to play)"></a>

[▶ Play the video](halloween-raven.mp4)

### Closing Statements
I hope you enjoyed this project, learned something, and got a few ideas of your own! It was a lot of fun to make, and I wont be stopping anytime soon. Please share and extension ideas, or requests for the Robot Troupe to act out.
