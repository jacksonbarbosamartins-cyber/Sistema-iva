import streamlit as st
import pandas as pd
import sqlite3
from io import BytesIO
import matplotlib.pyplot as plt
from datetime import datetime

DB = "ibscbs_system_prefill.db"

st.set_page_config(page_title="Sistema Contábil IBS/CBS - Profissional", layout="wide")
st.title("Sistema Contábil IBS/CBS — Profissional (com DRE/Balanço)")

# helpers
def run_query(query, params=()):
    conn = sqlite3.connect(DB)
    cur = conn.cursor()
    cur.execute(query, params)
    rows = cur.fetchall()
    cols = [description[0] for description in cur.description] if cur.description else []
    conn.close()
    return pd.DataFrame(rows, columns=cols) if cols else pd.DataFrame()

def get_params():
    df = run_query("SELECT * FROM parametros")
    if df.empty:
        return {"ibs_default":0.15,"cbs_default":0.088,"is_default":0.0,"split_percent":100.0}
    r = df.iloc[0]
    return {"ibs_default":r["ibs_default"],"cbs_default":r["cbs_default"],"is_default":r["is_default"],"split_percent":r["split_percent"]}

def compute_taxes(base, ibs_rate, cbs_rate, is_rate, interestadual=False, aliq_int=0.0, split=False, split_percent=100.0):
    ibs = base * ibs_rate
    cbs = base * cbs_rate
    is_v = base * is_rate
    difal = 0.0
    if interestadual:
        difal = base * max(0.0, 0.17 - aliq_int)
    retained = (ibs + cbs + is_v) * (split_percent/100.0) if split else 0.0
    net = base if split else base + ibs + cbs + is_v
    return dict(IBS=ibs, CBS=cbs, IS=is_v, DIFAL=difal, Retained=retained, Net=net)

# Dashboard
st.header("Resumo e KPIs")
df_items = run_query("SELECT * FROM itens")
df_vendas = run_query("SELECT * FROM vendas")
df_compras = run_query("SELECT * FROM compras")
df_lanc = run_query("SELECT * FROM lancamentos")
params = get_params()

col1, col2, col3 = st.columns(3)
col1.metric("Itens cadastrados", len(df_items))
col2.metric("Vendas registradas", len(df_vendas))
col3.metric("Compras registradas", len(df_compras))

st.markdown("---")
st.subheader("Apuração simplificada - visualizar por período")
period = st.selectbox("Período", ["Mensal","Trimestral"], index=0)
if df_vendas.empty:
    st.info("Nenhuma venda cadastrada")
else:
    df = df_vendas.merge(df_items, on="itemid", how="left")
    df["data_dt"] = pd.to_datetime(df["data"])
    if period=="Mensal":
        df["per"] = df["data_dt"].dt.to_period("M").astype(str)
    else:
        df["per"] = df["data_dt"].dt.to_period("Q").astype(str)
    # compute taxes per row
    rows = []
    for _, r in df.iterrows():
        ibs_rate = r["ibs_override"] if pd.notna(r["ibs_override"]) else params["ibs_default"]
        cbs_rate = r["cbs_override"] if pd.notna(r["cbs_override"]) else params["cbs_default"]
        is_rate = params["is_default"] if str(r["imposto_seletivo"]).upper()!="SIM" else 0.12
        taxes = compute_taxes(r["base"], ibs_rate, cbs_rate, is_rate, bool(r["interestadual"]), r["aliquota_interestadual"], bool(r["splitpayment"]), params["split_percent"])
        row = dict(r)
        row.update(taxes)
        rows.append(row)
    df_tax = pd.DataFrame(rows)
    agg = df_tax.groupby("per").agg({"base":"sum","IBS":"sum","CBS":"sum","IS":"sum","DIFAL":"sum","Retained":"sum","Net":"sum"}).reset_index()
    # credits from purchases (simple assumption)
    if not df_compras.empty:
        dfc = df_compras.merge(df_items, on="itemid", how="left")
        dfc["per"] = pd.to_datetime(dfc["data"]).dt.to_period("M").astype(str) if period=="Mensal" else pd.to_datetime(dfc["data"]).dt.to_period("Q").astype(str)
        dfc["IBS_credit"] = dfc["base"] * params["ibs_default"]
        dfc["CBS_credit"] = dfc["base"] * params["cbs_default"]
        credits = dfc.groupby("per").agg({"IBS_credit":"sum","CBS_credit":"sum"}).reset_index()
    else:
        credits = pd.DataFrame(columns=["per","IBS_credit","CBS_credit"])
    apur = agg.merge(credits, on="per", how="left").fillna(0.0)
    apur["IBS_liq"] = apur["IBS"] - apur["IBS_credit"]
    apur["CBS_liq"] = apur["CBS"] - apur["CBS_credit"]
    apur["Tributo_Liq"] = apur["IBS_liq"] + apur["CBS_liq"] + apur["IS"] + apur["DIFAL"] - apur["Retained"]
    st.dataframe(apur)

    # gráfico de composição
    st.subheader("Composição de tributos (último período)")
    last = apur.iloc[-1]
    comp = {"IBS":last["IBS_liq"], "CBS":last["CBS_liq"], "IS":last["IS"], "DIFAL":last["DIFAL"]}
    fig, ax = plt.subplots(figsize=(6,4))
    ax.pie(list(comp.values()), labels=list(comp.keys()), autopct='%1.1f%%')
    st.pyplot(fig)

# DRE / Balanço simplificado
st.markdown("---")
st.subheader("DRE e Balanço (versão simplificada)")
# montar DRE: Receita - COGS - Despesas (simulação)
receitas = df_lanc[df_lanc["conta_c"]=="Receita de Vendas"]["valor"].sum() if not df_lanc.empty else 0.0
custos = df_lanc[df_lanc["conta_c"].isin(["IBS a Recolher","CBS a Recolher"])]["valor"].sum() if not df_lanc.empty else 0.0
lucro_bruto = receitas - custos
despesas = df_lanc[df_lanc["conta_c"].str.contains("Despesa", na=False)]["valor"].sum() if not df_lanc.empty else 0.0
lucro_liq = lucro_bruto - despesas
st.write(pd.DataFrame([{"Receita Bruta":receitas, "Custos (IBS/CBS)":custos, "Lucro Bruto":lucro_bruto, "Despesas":despesas, "Lucro Líquido":lucro_liq}]))
# Balanço muito simplificado: Ativo = Caixa + Créditos; Passivo = Tributos a recolher + Fornecedores
caixa = df_lanc[df_lanc["conta_d"]=="Caixa/Bancos"]["valor"].sum() if not df_lanc.empty else 0.0
creditos = df_lanc[df_lanc["conta_d"].str.contains("Crédito", na=False)]["valor"].sum() if not df_lanc.empty else 0.0
tribs = df_lanc[df_lanc["conta_c"].str.contains("a Recolher", na=False)]["valor"].sum() if not df_lanc.empty else 0.0
fornec = df_lanc[df_lanc["conta_c"].str.contains("Fornecedores", na=False)]["valor"].sum() if not df_lanc.empty else 0.0
st.write(pd.DataFrame([{"Caixa":caixa, "Créditos":creditos, "Tributos a Recolher":tribs, "Fornecedores":fornec}]))
# Exportadores
st.markdown("---")
st.subheader("Exportar dados")
if st.button("Exportar tudo para Excel"):
    conn = sqlite3.connect(DB)
    xls = BytesIO()
    with pd.ExcelWriter(xls, engine="openpyxl") as writer:
        for t in ["parametros","itens","vendas","compras","lancamentos"]:
            df = pd.read_sql_query(f"SELECT * FROM {t}", conn)
            df.to_excel(writer, sheet_name=t, index=False)
    xls.seek(0)
    st.download_button("Download Excel completo", xls, file_name="ibscbs_export_dados.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    conn.close()

st.sidebar.markdown("---")
st.sidebar.write("Sistema Contábil IBS/CBS - Profissional (exemplo pré-preenchido)")