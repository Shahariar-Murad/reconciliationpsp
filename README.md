# PSP to BridgerPay Reconciliation Tool

This Streamlit app reconciles PSP received payments against BridgerPay orchestrator records.

## What it finds
1. PSP received payment but BridgerPay is not approved.
2. BridgerPay approved payment but PSP received record is missing.

## Default PSP rules
- Axcess: `Result = ACK` means received. `NOK` means not received. Timezone GMT+0.
- N_AU: `Transaction Result = Approved`. Timezone GMT+3. In BridgerPay, PSP name is SafeCharge and MID contains AE.
- N_EU: `Transaction Result = Approved`. Timezone GMT+3. In BridgerPay, PSP name is SafeCharge and MID contains EU.
- PayPal: `Status = Completed`. Timezone GMT+1.
- Payabl/PBL: `Tx-Type = Capture` means received. In BridgerPay, PSP name is Innatech.
- Paysafe/PS: only USD currency; `Transaction Type = authorization` and `Status = Completed` means received.
- Trust Payment/TP: `Settle Status = 100` means received.
- Zen: only card payments; excludes Apple Pay and Google Pay.
- Unlimit/UL: `Status = Captured`. In BridgerPay, PSP name is CardPay.

## Deploy on Streamlit Cloud
1. Create a GitHub repository.
2. Upload `app.py`, `requirements.txt`, `.streamlit/config.toml`, and this README.
3. Go to Streamlit Cloud and select the repository.
4. Set main file path as `app.py`.
5. Deploy.

## Local run
```bash
pip install -r requirements.txt
streamlit run app.py
```
