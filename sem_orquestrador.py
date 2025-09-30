# 1. Salve como `main.py`
# 2. Instale as dependências: pip install fastapi "uvicorn[standard]" httpx
# 3. No terminal, execute: uvicorn main:app --reload

import uuid
import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

# --- Configuração da Aplicação FastAPI ---
app = FastAPI(
    title="Exemplo de Microsserviços Problemáticos",
    description="Simula uma arquitetura distribuída para demonstrar o desafio das transações."
)

# --- Modelos de Dados (Pydantic) ---
# Define a estrutura dos dados que serão recebidos nas requisições.
class Order(BaseModel):
    item_id: str
    quantity: int
    customer_id: str

# --- Simulação de Bancos de Dados ---
# Em um cenário real, cada serviço teria seu próprio banco de dados (PostgreSQL, MongoDB, etc.).
# Para simplificar, usaremos dicionários em memória.
db_orders = {}
db_inventory = {"item_123": {"name": "Teclado Mecânico RGB", "quantity": 5}}
db_payments = {}


# ==============================================================================
# 1. SERVIÇO DE INVENTÁRIO
# Responsável por gerenciar o estoque dos produtos.
# ==============================================================================
@app.post("/inventory/deduct", tags=["Inventário"])
async def deduct_inventory(order: Order):
    """
    Endpoint para deduzir itens do estoque.
    Ele verifica se o item existe e se a quantidade em estoque é suficiente.
    """
    item = db_inventory.get(order.item_id)

    # --- Ponto de falha 1: Estoque insuficiente ---
    if not item or item["quantity"] < order.quantity:
        raise HTTPException(status_code=400, detail="Estoque insuficiente ou item não encontrado.")

    # Deduz a quantidade do "banco de dados" de inventário.
    item["quantity"] -= order.quantity
    print(f"INVENTÁRIO: Estoque do item {order.item_id} atualizado para {item['quantity']}.")
    return {"status": "success", "item_id": order.item_id, "new_quantity": item["quantity"]}


# ==============================================================================
# 2. SERVIÇO DE PAGAMENTOS
# Responsável por processar os pagamentos.
# ==============================================================================
@app.post("/payments/process", tags=["Pagamentos"])
async def process_payment(order_id: str, amount: float):
    """
    Endpoint que simula o processamento de um pagamento.
    """
    # --- Ponto de falha 2: Pagamento recusado ---
    # Simula uma falha de pagamento para determinados clientes.
    if "cliente_sem_saldo" in order_id:
        raise HTTPException(status_code=400, detail="Pagamento recusado pela operadora.")

    # Registra o pagamento no "banco de dados" de pagamentos.
    db_payments[order_id] = {"status": "APROVADO", "amount": amount}
    print(f"PAGAMENTO: Pagamento para o pedido {order_id} APROVADO.")
    return {"status": "success", "order_id": order_id, "payment_status": "APROVADO"}


# ==============================================================================
# 3. SERVIÇO DE PEDIDOS (O Coordenador)
# Responsável por orquestrar o processo de criação de um pedido.
# ==============================================================================
@app.post("/orders", tags=["Pedidos"])
async def create_order(order: Order):
    """
    Endpoint principal que coordena a criação de um pedido,
    chamando os outros serviços em sequência.
    """
    order_id = f"order_{uuid.uuid4()}_{order.customer_id}"
    
    # --- ETAPA 1: Cria o pedido com status PENDENTE ---
    # A primeira ação é registrar a intenção de compra no seu próprio banco de dados.
    db_orders[order_id] = {"item_id": order.item_id, "quantity": order.quantity, "status": "PENDENTE"}
    print(f"PEDIDO: Pedido {order_id} criado com status PENDENTE.")

    # --- Bloco de comunicação com outros serviços ---
    # Em uma arquitetura real, as URLs seriam de outros servidores.
    base_url = "http://127.0.0.1:8000"
    
    async with httpx.AsyncClient() as client:
        try:
            # --- ETAPA 2: Tenta processar o pagamento ---
            # O serviço de Pedidos chama o serviço de Pagamentos via HTTP.
            print(f"PEDIDO -> PAGAMENTO: Solicitando pagamento para {order_id}.")
            payment_response = await client.post(
                f"{base_url}/payments/process",
                params={"order_id": order_id, "amount": 500.0} # Preço fixo para o exemplo
            )
            payment_response.raise_for_status() # Lança uma exceção se o status for 4xx ou 5xx.

            # --- ETAPA 3: Tenta deduzir o item do inventário ---
            # Somente se o pagamento for bem-sucedido, ele prossegue.
            print(f"PEDIDO -> INVENTÁRIO: Solicitando dedução do estoque para {order.item_id}.")
            inventory_response = await client.post(
                f"{base_url}/inventory/deduct",
                json=order.dict()
            )
            inventory_response.raise_for_status()

        except httpx.HTTPStatusError as e:
            # --- PONTO CRÍTICO DE FALHA ---
            # Aqui está o problema central. Uma das etapas falhou.
            # O que fazemos agora?
            error_detail = e.response.json().get("detail")
            
            if "/payments/" in str(e.request.url):
                # Se o pagamento falhou, o estado ainda é relativamente consistente.
                # Apenas marcamos o pedido como falho.
                db_orders[order_id]["status"] = "FALHA_PAGAMENTO"
                print(f"ERRO: Falha no pagamento do pedido {order_id}. Status atualizado.")
                raise HTTPException(status_code=400, detail=f"Falha no pagamento: {error_detail}")
            
            elif "/inventory/" in str(e.request.url):
                # ### ESTE É O PIOR CENÁRIO ###
                # O pagamento foi APROVADO, mas o inventário FALHOU.
                # O cliente foi cobrado, mas não receberá o produto.
                # O sistema está agora em um estado INCONSISTENTE.
                db_orders[order_id]["status"] = "FALHA_INVENTARIO_PAGAMENTO_EFETUADO"
                print(f"ERRO CRÍTICO: O pagamento do pedido {order_id} foi processado, mas o estoque falhou.")
                # Não há uma ação de compensação aqui! O dinheiro não foi estornado.
                raise HTTPException(status_code=500, detail=f"INCONSISTÊNCIA DE DADOS: {error_detail}. Pagamento realizado mas estoque insuficiente.")

    # --- Caminho Feliz: Todas as etapas foram concluídas com sucesso ---
    db_orders[order_id]["status"] = "CONCLUÍDO"
    print(f"PEDIDO: Pedido {order_id} concluído com sucesso!")
    return {"order_id": order_id, "status": "CONCLUÍDO", "details": db_orders[order_id]}
