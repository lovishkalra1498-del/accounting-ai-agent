import streamlit as st
from src.clean import load_bank, load_gl
from src.match import match_exact
from src.recurring import make_journals

st.title("Accounting AI Agent")
st.write("Uses bank.csv and gl_cash.csv from the data folder.")

if st.button("Run"):
    bank = load_bank("data/bank.csv")
    gl = load_gl("data/gl_cash.csv")
    matched, unmatched = match_exact(bank, gl)
    st.write("Matched lines:", len(matched))
    st.write("Unmatched lines:", len(unmatched))
    st.subheader("Unmatched - please check these")
    st.dataframe(unmatched)
    st.subheader("Draft journals - please review")
    st.dataframe(make_journals())
