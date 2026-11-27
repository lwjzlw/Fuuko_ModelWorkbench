"""Eight-bar scene cue for comparing different performances of the same sketch."""


def expressive_example():
    def flute(bar, beat, pitch, length, velocity=76):
        return {"bar": bar, "beat": beat, "pitch": pitch, "length": length, "velocity": velocity}

    accompaniment = {"piano": "arp", "strings": "pad", "bass": "sustain"}
    return {
        "version": 1, "title": "窗边的回答", "bpm": 100, "meter": [4, 4],
        "sections": [
            {"name": "问句", "chords": ["Fmaj7", "Dm7", "Bbmaj7", "C7"],
             "parts": accompaniment.copy(),
             "expression": {
                 "piano": {"velocity_curve": [[0, -21], [8, -9], [14, -17]]},
                 "flute": {"velocity_curve": [[0, -7], [8, 7], [15, -13]], "breath": 0.5},
                 "strings": {"voice_leading": "nearest"}}},
            {"name": "回答", "chords": ["Fmaj7", "Gm7", "C7", "F"],
             "parts": accompaniment.copy(),
             "expression": {
                 "piano": {"velocity_curve": [[0, -16], [8, -5], [15.5, -24]]},
                 "flute": {"velocity_curve": [[0, 3], [7.5, 14], [14, -10]]},
                 "strings": {"voice_leading": "nearest"}}}],
        "notes": {"flute": [
            flute(1, 1.5, "A4", 0.5), flute(1, 2, "C5", 1), flute(1, 3, "D5", 1.75),
            flute(2, 2, "A4", 1.5), flute(3, 1, "F5", 1.5), flute(3, 3, "D5", 0.75),
            flute(4, 0, "C5", 1.5), flute(4, 2, "G4", 2),
            flute(5, 0, "A4", 0.5), flute(5, 0.5, "C5", 1), flute(5, 1.5, "D5", 2),
            flute(6, 0.5, "Bb4", 1), flute(6, 2, "D5", 0.75), flute(6, 3, "G5", 1.5),
            flute(7, 1, "E5", 1), flute(7, 2.5, "D5", 1), flute(8, 0, "C5", 1), flute(8, 1.5, "F4", 2)]},
        "expression_cc": {"strings": [
            {"bar": 1, "beat": 0, "value": 62}, {"bar": 3, "beat": 1, "value": 94},
            {"bar": 4, "beat": 3.5, "value": 65}, {"bar": 6, "beat": 3, "value": 109},
            {"bar": 8, "beat": 3.5, "value": 58}]}}
