"""Editable scene cues. Each demonstrates a specific arranging decision."""

SCENES = {
    "quiet-piano": "留白独奏。右手三音问句；左手只在台词间补入。末句逐渐放慢，分次踩放踏板。",
    "lantern-waltz": "三拍子的重逢。低音走向属和弦，长笛延后接句，吉他和弦依次起音。",
    "uneven-steps": "悬疑脚步。切分低音留出空拍，短暂换成 2/4，让下一次动机提前到来。",
    "corridor-return": "六八拍的 32 小节再现。保留开头三个音，改变句尾，让弦乐接话，再让长笛延后解决。",
}


def _notes(rows):
    return [dict(bar=bar, beat=beat, pitch=pitch, length=length, velocity=velocity)
            for bar, beat, pitch, length, velocity in rows]


def _cc(rows):
    return [dict(bar=bar, beat=beat, value=value) for bar, beat, value in rows]


def _corridor_return():
    # Eight-bar phrases share a two-bar head. Beat positions are quarter notes,
    # so a 6/8 bar ends at 3 and its two main pulses fall at 0 and 1.5.
    head = [(1,.5,"A4",.5,63), (1,1,"C5",.5,72), (1,1.5,"B4",1,66),
            (2,0,"A4",1.5,68), (2,2,"G4",.5,55)]
    middle = [(3,.5,"G4",.5,58), (3,1,"B4",.5,64), (3,1.5,"C5",1.25,70),
              (4,0,"D5",1.5,72), (4,2,"B4",.5,58),
              (5,0,"A4",1,64), (5,1.5,"F4",1,60),
              (6,.5,"F4",.5,60), (6,1,"A4",.5,65), (6,1.5,"B4",1,67)]
    question = [(7,0,"A4",1.5,68), (7,1.5,"B4",1,71), (8,0,"G#4",1.5,64)]
    answer = [(7,0,"B4",1.5,67), (7,2,"G#4",.5,61), (8,0,"A4",2,62)]
    # D5 is the seventh of E7. It crosses the final bar line above the new
    # bass A; the descent to C5 comes half a quarter note after the bass.
    return_end = [(7,.5,"A4",.5,65), (7,1,"C5",.5,69), (7,1.5,"B4",.75,64),
                  (7,2.5,"D5",1,68), (8,.5,"C5",.75,59), (8,1.5,"A4",1,55)]
    flute = []
    for first, ending in ((1,question), (9,answer), (25,return_end)):
        flute.extend((first+bar-1, beat, pitch, length, vel)
                     for bar,beat,pitch,length,vel in head+middle+ending)
    bridge = [(17,0,"E4",2,49), (18,0,"D4",1.5,57), (18,2,"G4",.75,61),
              (19,0,"E4",2,56), (20,0,"B3",2,50),
              (21,0,"A3",1.5,54), (21,1.5,"C4",1,61), (22,0,"D4",2,66),
              (23,0,"F4",1,68), (23,1.5,"D4",1,59), (24,0,"B3",1.5,54)]
    first_six = ["Am","Fmaj7","C/E","G","Dm7","Bm7b5"]
    return {
        "version":1, "title":"回到长廊", "bpm":84, "meter":[6,8],
        "sections":[
            {"name":"A · 问", "chords":first_six+["E7sus4","E7"], "parts":{"piano":"arp"}},
            {"name":"A′ · 换低音", "chords":["Am/C",*first_six[1:],"E7","Am"],
             "parts":{"guitar":"open_strum","bass":"sustain"}},
            {"name":"B · 弦乐接话", "chords":["C6/9","G/B","Am7","Em/G","Fmaj7","Dm7","Bm7b5","E7"],
             "parts":{"bass":"sustain"}},
            {"name":"A″ · 迟半拍落下", "chords":first_six+[[{"beat":0,"chord":"E7sus4"},
                                                   {"beat":1.5,"chord":"E7"}],"Am"],
             "parts":{"piano":"open_pad"}},
        ],
        "notes":{"flute":_notes(flute), "strings":_notes(bridge)},
        "controllers":{"strings":{"cc11":_cc([(17,0,55),(19,0,70),(21,0,61),(23,0,85),(24,1.5,52)])}},
    }


def scene(name):
    if name not in SCENES:
        raise ValueError("scene must be one of " + ", ".join(SCENES))
    if name == "corridor-return":
        return _corridor_return()
    if name == "quiet-piano":
        return {
            "version": 1, "title": "话音落下", "bpm": 76, "meter": [4, 4],
            "sections": [{"name": "问", "chords": ["Fmaj7", "C/E"]},
                         {"name": "答", "chords": [[{"beat": 0, "chord": "Dm7"},
                                                    {"beat": 2, "chord": "C7"}], "F"]}],
            "tempo_changes": [{"bar": 4, "beat": 0, "bpm": 76},
                              {"bar": 4, "beat": 3, "bpm": 58, "transition": "linear"}],
            "notes": {"piano": _notes([
                (1, 0, "F3", 1, 45), (1, 0.5, "C4", 0.75, 39),
                (1, 1.5, "A4", 0.5, 54), (1, 2, "C5", 0.875, 67), (1, 3, "G4", 0.5, 49),
                (2, 0, "E3", 0.75, 43), (2, 0.5, "G3", 0.5, 40), (2, 1, "E4", 0.75, 51),
                (3, 0, "D3", 0.75, 49), (3, 0.5, "A3", 0.5, 43), (3, 1, "A4", 0.5, 57),
                (3, 1.5, "C5", 0.5, 66), (3, 2, "C3", 0.875, 47), (3, 2, "D5", 0.75, 75),
                (3, 2.875, "C5", 0.625, 58), (3, 3.5, "Bb4", 0.5, 52),
                (4, 0, "F3", 1, 48), (4, 0, "A4", 1.375, 56),
                (4, 1.5, "C4", 0.75, 42), (4, 2.5, "F4", 1.25, 46),
            ])},
            "controllers": {"piano": {"cc64": _cc([
                (1, 0.125, 127), (1, 3.5, 0), (2, 0.125, 127), (2, 1.875, 0),
                (3, 0.125, 127), (3, 1.875, 0), (3, 2.125, 127), (3, 3.875, 0),
                (4, 0.125, 127), (4, 3.875, 0),
            ])}},
        }
    if name == "lantern-waltz":
        return {
            "version": 1, "title": "灯影转身", "bpm": 96, "meter": [3, 4],
            "sections": [{"name": "先认出脚步", "chords": ["G", "D/F#", "Em7"],
                          "parts": {"guitar": "strum"}},
                         {"name": "回头", "chords": ["Cmaj7", [{"beat": 0, "chord": "Am7"},
                                                             {"beat": 2, "chord": "D7"}], "G"],
                          "parts": {"strings": "pad"},
                          "expression": {"strings": {"voice_leading": "nearest"}}}],
            "notes": {
                "bass": _notes([(1, 0, "G2", 1.25, 61), (2, 0, "F#2", 1, 55),
                                (2, 2.5, "D2", 0.375, 44), (3, 0, "E2", 1.75, 56),
                                (4, 0, "C3", 1.375, 58), (4, 2.5, "B2", 0.375, 41),
                                (5, 0, "A2", 1.375, 56), (5, 2, "D2", 0.75, 63),
                                (6, 0, "G2", 2, 53)]),
                "flute": _notes([(1, 1, "B4", 0.5, 54), (1, 1.5, "D5", 0.875, 65),
                                 (2, 0, "A4", 1.5, 57), (3, 1.5, "B4", 0.75, 50),
                                 (4, 0.5, "E5", 0.5, 61), (4, 1, "G5", 1.375, 77),
                                 (5, 0, "E5", 0.875, 65), (5, 1.5, "C5", 1.25, 58),
                                 (6, 0, "B4", 2.25, 53)]),
            },
            "controllers": {"strings": {"cc11": _cc([(4, 0, 61), (4, 2, 84),
                                                     (5, 2, 92), (6, 2.5, 60)])}},
        }
    return {
        "version": 1, "title": "少了一步", "bpm": 112, "meter": [4, 4],
        "meter_changes": [{"bar": 3, "meter": [2, 4]}, {"bar": 4, "meter": [4, 4]}],
        "sections": [{"name": "脚步", "chords": ["Dm", "Dm/C", "Bb"]},
                     {"name": "门后", "chords": ["A7", "Dm"]}],
        "notes": {
            "bass": _notes([(1, 0.5, "D2", 0.375, 71), (1, 1.75, "A2", 0.25, 51),
                            (1, 3, "D3", 0.5, 65), (2, 0.5, "C2", 0.375, 68),
                            (2, 1.75, "A2", 0.25, 49), (2, 3, "C3", 0.375, 62),
                            (3, 0.5, "Bb2", 0.375, 71), (4, 0, "A2", 1.25, 78),
                            (4, 2.75, "C#3", 0.5, 55), (5, 0, "D3", 1.5, 59)]),
            "flute": _notes([(1, 2.25, "A4", 0.375, 58), (1, 2.75, "Bb4", 0.25, 48),
                             (2, 2.25, "A4", 0.375, 57), (2, 2.75, "C5", 0.25, 51),
                             (3, 1.25, "D5", 0.25, 53), (4, 1.5, "E5", 0.875, 74),
                             (5, 0.5, "D5", 1.25, 54)]),
            "strings": _notes([(2, 3.5, "F4", 1.75, 47), (4, 0, "G4", 2, 54),
                               (4, 2, "E4", 1.5, 48), (5, 0, "F4", 1.5, 46)]),
        },
    }
