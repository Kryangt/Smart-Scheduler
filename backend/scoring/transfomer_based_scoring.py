import pandas as pd
from typing import Any
import math
import torch
import numpy as np
from sklearn.model_selection import train_test_split
def load_dataset(file_path: str) -> pd.DataFrame:
    """
    TODO:
    1. Load the CSV dataset.
    2. Validate required columns.
    3. Handle missing or invalid values.

    Returns:
        Raw DataFrame.
    """
    df = pd.read_csv(file_path)
    required_cols = {"user_id", "preferences", "taskA", "durationA", "taskB", "durationB", "time_slots", "result"}
    
    missing_cols = required_cols - set(df.columns) #set turn df.columns into a set of column names

    if len(missing_cols) != 0:
        raise ValueError("Missing columns in the dataset!")

    return df



def extract_user_data(df: pd.DataFrame):
    candidate_A = []
    candidate_B = []
    time_slots = []
    preferences = []
    results = []

    for row in df.itertuples(index=False):
        user_id, preference, taskA, durationA, taskB, durationB, timeSlot, result = row

        candidate_A.append({"user_id": user_id,"task": taskA,"duration": durationA})

        candidate_B.append({"user_id": user_id,"task": taskB,"duration": durationB})

        time_slots.append(encode_time(timeSlot))
        preferences.append(preference)
        results.append(int(result))

    return candidate_A, candidate_B, preferences, time_slots, results

def encode_time(time: int) -> dict[str, float]:
    """
    1. Convert time to minutes since midnight.
    2. Encode time using sine and cosine.
    3. Return the encoded values.

    Example:
        "11:15 AM" -> {
            "minutes": 675,
            "sin": ...,
            "cos": ...
        }
    """

    #To avoid the big gap between 11:59 pm and 12:00 am (which in our sense should almost be equivalent), we want to code the minutes in terms of sin and cos

    theta = (2 * math.pi * 1440)
    sin_theta = math.sin(theta)
    cos_theta = math.cos(theta)

    return {
        "minutes": time,
        "sin": sin_theta,
        "cos": cos_theta
    }


def prepare_model_inputs(candidateA: list[dict[str, Any]], candidateB: list[dict[str, Any]], preferences,time_slot, result, tokenizer):
    """
    TODO:
    1. Pair each candidate with its shared user preferences.
    2. Tokenize candidate A and B independently.
    3. Convert time and duration into numerical features.
    4. Convert comparison labels into tensors.
    5. Return model-ready inputs for both candidates.

    Returns:
        encoded_A, encoded_B, labels
    """

    preferences_A = []
    preferences_B = []
    tasks_A = []
    tasks_B = []
    numerical_A = []
    numerical_B = []

    for A, B, preference, time in zip(candidateA, candidateB, preferences, time_slot):
        preferences_A.append(preference)
        preferences_B.append(preference)

        tasks_A.append(A["task"])
        tasks_B.append(B["task"])

        # Shared time slot, different durations
        numerical_A.append([time["sin"], time["cos"], A["duration"] / 480])

        numerical_B.append([time["sin"], time["cos"], B["duration"] / 480])

    # Tokenize candidate A
    encoded_A = tokenizer(preferences_A, tasks_A, padding=True, truncation=True, return_tensors="pt")

    # Tokenize candidate B
    encoded_B = tokenizer(preferences_B,tasks_B,padding=True,truncation=True,return_tensors="pt")

    # Add numerical features
    encoded_A["numerical_features"] = torch.tensor(numerical_A, dtype=torch.float32)

    encoded_B["numerical_features"] = torch.tensor(numerical_B, dtype=torch.float32)

    # Comparison labels: 1 = A preferred, 0 = B preferred
    labels = torch.tensor(result, dtype=torch.float32)

    return encoded_A, encoded_B, labels

def split_dataset(user_data: list[dict[str, Any]]):
    """
    TODO:
    1. Split data into training, validation, and test sets.
    2. Prevent data leakage between splits.
    3. Keep examples from the same user grouped together
       if evaluating generalization to unseen users.

    Returns:
        train_data, val_data, test_data
    """

    Train, Temp= train_test_split(user_data, test_size=0.2)

    Test, Eval = train_test_split(Temp, test_size= 0.5)

    return Train, Test, Eval