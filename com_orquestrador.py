# Para executar este código:
# 1. Salve como `main_saga.py`
# 2. Instale as dependências: pip install fastapi "uvicorn[standard]" httpx
# 3. No terminal, execute: uvicorn main_saga:app --reload

import uuid
import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import copy

# --- Configuração da Aplicação FastAPI ---
app = FastAPI(
    title="Orquestrador SAGA com FastAPI",
    description="Demonstra o padrão SAGA para gerenciar transações distribuídas."
)

# --- Modelos de Dados (Pydantic) ---
class Order(BaseModel):
    item_id: str
    quantity: int
    customer_id: str

# --- Simulação de Bancos de Dados ---
# Usaremos uma cópia profunda (deepcopy) para resetar o estado entre as chamadas e facilitar os testes.
initial_db_inventory = {"item_123": {"name": "Teclado Mecânico RGB", "quantity": 5}}
db_orders = {}
db_inventory = {}
db_payments = {}

# Função para resetar os "bancos de dados" em memória antes de cada pedido
def reset_dbs():
    global db_inventory, db_payments
    db_inventory = copy.deepcopy(initial_db_inventory)
    db_payments.clear()


# ==============================================================================
# 1. SERVIÇO DE INVENTÁRIO (com ação compensatória)
# ==============================================================================
@app.post("/inventory/deduct", tags=["Inventário"])
async def deduct_inventory(order: Order):
    item = db_inventory.get(order.item_id)
    if not item or item["quantity"] < order.quantity:
        raise HTTPException(status_code=400, detail="Estoque insuficiente ou item não encontrado.")
    
    item["quantity"] -= order.quantity
    print(f"✅ INVENTÁRIO: Estoque do item {order.item_id} deduzido para {item['quantity']}.")
    return {"status": "success", "item_id": order.item_id, "new_quantity": item["quantity"]}

# --- AÇÃO COMPENSATÓRIA ---
@app.post("/inventory/restore", tags=["Inventário"])
async def restore_inventory(order: Order):
    """
    Endpoint de compensação. Adiciona a quantidade do item de volta ao estoque.
    """
    item = db_inventory.get(order.item_id)
    if item:
        item["quantity"] += order.quantity
        print(f"⏪ INVENTÁRIO: Estoque do item {order.item_id} RESTAURADO para {item['quantity']}.")
    return {"status": "restored"}


# ==============================================================================
# 2. SERVIÇO DE PAGAMENTOS (com ação compensatória)
# ==============================================================================
@app.post("/payments/process", tags=["Pagamentos"])
async def process_payment(order_id: str, customer_id: str):
    if "cliente_sem_saldo" in customer_id:
        raise HTTPException(status_code=400, detail="Pagamento recusado pela operadora.")
    
    db_payments[order_id] = {"status": "APROVADO", "customer_id": customer_id}
    print(f"✅ PAGAMENTO: Pagamento para o pedido {order_id} APROVADO.")
    return {"status": "success", "order_id": order_id, "payment_status": "APROVADO"}

# --- AÇÃO COMPENSATÓRIA ---
@app.post("/payments/refund", tags=["Pagamentos"])
async def refund_payment(order_id: str):
    """
    Endpoint de compensação. Reverte o pagamento, marcando-o como estornado.
    """
    if order_id in db_payments:
        db_payments[order_id]["status"] = "ESTORNADO"
        print(f"⏪ PAGAMENTO: Pagamento para o pedido {order_id} ESTORNADO.")
    return {"status": "refunded"}


# ==============================================================================
# 3. SERVIÇO DE PEDIDOS (O ORQUESTRADOR SAGA)
# ==============================================================================
@app.post("/orders/saga", tags=["Pedidos - SAGA"])
async def create_order_saga(order: Order):
    """
    Endpoint que atua como o Orquestrador SAGA.
    Ele gerencia o fluxo da transação e as compensações.
    """
    reset_dbs() # Reseta os DBs para um teste limpo
    order_id = f"order_{uuid.uuid4()}"
    db_orders[order_id] = {"details": order.dict(), "status": "INICIADO"}
    print(f"🚀 SAGA INICIADA para o pedido {order_id}.")

    # --- Definição da SAGA: Ações e suas Compensações ---
    # Cada etapa define a ação a ser executada e a ação de compensação correspondente.
    saga_steps = [
        {
            "name": "Pagamento",
            "action": {"method": "POST", "url": "/payments/process", "params": {"order_id": order_id, "customer_id": order.customer_id}},
            "compensation": {"method": "POST", "url": "/payments/refund", "params": {"order_id": order_id}}
        },
        {
            "name": "Inventário",
            "action": {"method": "POST", "url": "/inventory/deduct", "json": order.dict()},
            "compensation": {"method": "POST", "url": "/inventory/restore", "json": order.dict()}
        }
    ]

    completed_compensations = []
    base_url = "http://127.0.0.1:8000"

    async with httpx.AsyncClient() as client:
        try:
            # --- Execução das Etapas da SAGA ---
            for step in saga_steps:
                print(f"  -> Executando etapa: {step['name']}...")
                db_orders[order_id]["status"] = f"EXECUTANDO_{step['name'].upper()}"
                
                # Executa a ação principal
                req = client.build_request(
                    method=step["action"]["method"],
                    url=base_url + step["action"]["url"],
                    json=step["action"].get("json"),
                    params=step["action"].get("params")
                )
                response = await client.send(req)
                response.raise_for_status()

                # Se a ação foi bem-sucedida, adiciona sua compensação à lista de rollback
                completed_compensations.append(step["compensation"])

        except httpx.HTTPStatusError as e:
            # --- LÓGICA DE ROLLBACK ---
            # Uma etapa falhou. O orquestrador agora executa as compensações em ordem inversa.
            print(f"❌ FALHA na etapa! Detalhe: {e.response.text}")
            print(f"⏪ INICIANDO ROLLBACK para o pedido {order_id}...")
            db_orders[order_id]["status"] = "REVERTENDO"

            for compensation in reversed(completed_compensations):
                print(f"  -> Revertendo etapa via {compensation['url']}...")
                try:
                    req = client.build_request(
                        method=compensation["method"],
                        url=base_url + compensation["url"],
                        json=compensation.get("json"),
                        params=compensation.get("params")
                    )
                    await client.send(req)
                except httpx.RequestError as comp_err:
                    # Em um sistema real, falhas na compensação são críticas e precisam de tratamento especial
                    # (ex: retry, alerta para intervenção manual).
                    print(f"🚨 ERRO CRÍTICO AO COMPENSAR: {comp_err}")
                    db_orders[order_id]["status"] = "FALHA_NA_REVERSAO"
                    raise HTTPException(status_code=500, detail="Falha crítica no processo de rollback.")

            db_orders[order_id]["status"] = "FALHOU"
            raise HTTPException(status_code=400, detail=f"O processo do pedido falhou e foi revertido. Motivo: {e.response.json().get('detail')}")

    # --- Caminho Feliz: SAGA concluída com sucesso ---
    db_orders[order_id]["status"] = "CONCLUÍDO"
    print(f"✅ SAGA CONCLUÍDA com sucesso para o pedido {order_id}!")
    return {"order_id": order_id, "status": "CONCLUÍDO"}
