from transformers import AutoModel
import torch
import torch.nn as nn

def load_bert_model(model_name: str = "bert-base-uncased"):
    """
    TODO:
    1. Load the pretrained BERT model using AutoModel.
    2. Return the model.

    Note:
        BERT-base produces a 768-dimensional representation
        for each token.
    """

    return AutoModel.from_pretrained(model_name)


class ScheduleScoringModel(nn.Module):

    def __init__(self, bert_model):
        super().__init__()

        """
        TODO:
        1. Store the pretrained BERT model.
        2. Determine the size of BERT's hidden representation.
        3. Create an MLP scoring head using nn.Linear and nn.ReLU.

        Input to MLP:
            BERT representation: 768 features
            Numerical features: 3
                - time_sin
                - time_cos
                - duration

        Output:
            One predicted score between 0 and 1.
        """

        self.bert_encoder = bert_model
        #the size of bert_encoder will be 768 + 3 = 771, where 3 is the special character
        self.mlp = nn.Sequential(
            nn.Linear(771, 128),
            nn.ReLU(),
            nn.Linear(128, 1),
            nn.Sigmoid()
        )

    def forward(self, input_ids, attention_mask, numerical_features, token_type_ids=None):
        """
        TODO:
        1. Pass input_ids, attention_mask, and token_type_ids
           into the pretrained BERT model.
        2. Extract the final [CLS] token representation.
        3. Concatenate the [CLS] representation with
           numerical_features.
        4. Pass the combined representation through the MLP.
        5. Return the predicted scores.

        Expected output shape:
            [batch_size]
        """

        output = self.bert_encoder(input_ids = input_ids, 
                                   attention_mask = attention_mask, 
                                   token_type_ids = token_type_ids)

        # output = 
        # {
        #     last_hidden_state [# of sample, # tokens per sample, # 768]
        #     pooler_output [# of sample, # 768]
        # }

        extract_cls_embedding = output.last_hidden_state[:, 0, :]#CLS contains summary numerical representation of each candidate #[num of candidates, 768 representations]


        update_cls_embedding = torch.cat(
            [extract_cls_embedding, numerical_features],
            dim = 1
        ) #[num of candidates, 768 representations + numerical_features]

        score = self.mlp(update_cls_embedding)
        return score