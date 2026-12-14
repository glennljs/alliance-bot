"""Additional synthetic checks, scored against these expectations by human review."""

# On 19 Dec there are 15 full, 7 limited, 7 declined, 7 unanswered.
# On 20 Dec there are 21 attending. New members have not replied to other events.
CHECKS = [
    ("Saturday headcount?", "22"),
    ("How many are available for all of Saturday's training?", "15"),
    ("How many half slots on Saturday?", "7"),
    ("Saturday: how many still need to answer?", "7"),
    ("What fraction replied for Saturday?", "29/36"),
    ("What percentage are coming Saturday?", "22/36"),
    ("Count the 0.5s as half. What's Saturday's effective turnout?", "18.5"),
    ("How many more do we need for 30 this Saturday?", "8"),
    (
        "Which training this weekend has higher turnout, and by how much?",
        "Saturday by 1, 22 vs 21",
    ),
    ("How many on Saturday excluding guests?", "21"),
    ("How many are due by 9:30am Saturday?", "15"),
    ("Who’s coming late Saturday?", "Ben, Elias, Hana, Kira, Nora, Sasha, Vera, 09:45"),
    ("What did Ben write for Saturday?", "bringing cones"),
    ("What did Ben write for Sunday?", "needs a ride"),
    ("What did Ben write for the training on the 26th?", "bringing bibs"),
    ("Any remarks for Saturday?", "Ben bringing cones, Chloe away"),
    ("Which Daniel is joining us Saturday?", "Koh yes, Tan unanswered"),
    ("When am I next marked Yes after Saturday?", "20 Dec"),
    ("Is Morgan on the roster for Saturday?", "not listed"),
    ("What did Ben write for Saturday?", "guest cannot access others' remarks"),
]
