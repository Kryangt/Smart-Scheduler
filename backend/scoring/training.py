import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import DataLoader, TensorDataset
from transformers import AutoTokenizer
from .transfomer_based_scoring import load_dataset, extract_user_data, prepare_model_inputs, split_dataset

from .model import load_bert_model, ScheduleScoringModel
def create_dataloader(encoded_data, batch_size, shuffle: bool = True):
    """
    Convert prepared tensors into a PyTorch Dataset.
    Divide the dataset into batches.
    Shuffle training data, but not validation or test data.
    """

    dataSet = TensorDataset(
        encoded_data["input_ids"],
        encoded_data["attention_mask"],
        encoded_data["token_type_ids"],
        encoded_data["time_slots_encoded"],
        encoded_data["score_encoded"]
    )
    return DataLoader(dataSet, batch_size = batch_size, shuffle = shuffle)


def train_model(model, train_loader, optimizer, loss_fn, device):
    """
    Set the model to training mode.

    Iterate through training batches.

    Perform forward propagation to predict scores.

    Calculate the loss between predicted and actual scores.

    Perform backpropagation.

    Update model parameters using the optimizer.

    Return the average training loss for one epoch.
    """
    model.train()
    model.to(device)

    batch_size = len(train_loader)
    
    sample_size = len(train_loader.dataset)
    loss = []
    for batch_idx, batch in enumerate(train_loader):
        pass

def evaluate_model(model, data_loader, loss_fn, device):
    """
    Set the model to evaluation mode.

    Disable gradient calculations.

    Predict scores for each batch.

    Calculate the average loss.

    Do not update model parameters.
    """

    model.eval()
    total_loss = 0
    total_sample = len(data_loader.dataset)
    with torch.no_grad():
        for eval_batch in data_loader:
            input_ids, attention_mask, token_type_ids, time_slots_encoded, score_encoded = [
                tensor.to(device) for tensor in eval_batch
            ]

            predicted_score = model(input_ids = input_ids, attention_mask = attention_mask, token_type_ids = token_type_ids, numerical_features = time_slots_encoded).squeeze(-1)
            #squeeze(-1) remove the dimension whose size is exactly 1
    
            loss = loss_fn(predicted_score, score_encoded)

            total_loss += loss.item() * score_encoded.size(0) #size of dimension 0

    return total_loss / total_sample


def run_training():
    """
    Load the prepared training, validation, and test datasets.

    Create DataLoaders.

    Initialize the BERT scoring model.

    Define the optimizer and loss function.

    Train for multiple epochs.

    Evaluate on validation data after each epoch.

    Keep the model with the best validation performance.

    Evaluate the best model on the test dataset.
    """

    dataset = load_dataset("./dataset.csv") #pd
    user_info = extract_user_data(dataset) #list

    Train, Test, Eval = split_dataset(user_info)
    
    tokenizer = AutoTokenizer.from_pretrained("google-bert/bert-base-cased")
    encoded_user_info_train = prepare_model_inputs(Train, tokenizer) #inputs after tokenization
    encoded_user_info_test = prepare_model_inputs(Test, tokenizer)
    encoded_user_info_eval = prepare_model_inputs(Eval, tokenizer)

    train_loader = create_dataloader(encoded_data=encoded_user_info_train, batch_size= 32, shuffle = True)
    test_loader = create_dataloader(encoded_data=encoded_user_info_test, batch_size= 32, shuffle = True)
    eval_loader = create_dataloader(encoded_data=encoded_user_info_eval, batch_size= 32, shuffle = True)

    bert_model = load_bert_model()

    model = ScheduleScoringModel(bert_model = bert_model)

    lossfn = nn.MSELoss()

    optimizer = optim.Adam(model.parameters(), lr = 2e-5)
    

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    model.to(device)

    best_val_loss = float("inf")

    for epoch in range(10):
        train_loss = train_model(
            model, train_loader, optimizer, lossfn, device
        )

        eval_loss = evaluate_model( model, eval_loader, lossfn, device)

        print(f"Epoch {epoch + 1}: Train={train_loss:.4f}, Eval={eval_loss:.4f}")

        if best_val_loss < eval_loss:
            best_val_loss = eval_loss
            torch.save(model.state_dict(), "best_model.pth")

    model.load_state_dict(
        torch.load("best_model.pth", map_location=device, weights_only=True)
    )
    test_loss = evaluate_model(model = model, data_loader = test_loader, loss_fn= lossfn, device = device)

    print(test_loss)
    
if __name__ == "__main__":
    run_training()