const switchBtn = document.getElementById('switchBtn');
//Direcionamento das páginas
if (switchBtn)  {
    switchBtn.addEventListener('click', () => {
    const Direita = switchBtn.classList.contains('right');
    if (Direita) {
    window.location.href = 'Cadastro.html';
    } else {
    window.location.href = 'Login.html';
    }
})
}
// 'Pegando' dados dos formulário e preparando para enviar ao python
const formulario = document.querySelector('form');
const checkbox = document.getElementById('terms');
if (checkbox.checked) {
if (formulario) {
    formulario.addEventListener('submit', async (e) => {
    e.preventDefault(); 

    const formData = new FormData(formulario);
    const dados = Object.fromEntries(formData.entries());

    const ehCadastro = window.location.pathname.includes('cadastro');
    const rotaPython = ehCadastro ? '/api/cadastrar' : '/api/login';

    try {
        const Resposta = await fetch(rotaPython,{
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify(dados)
        });

        const resultado = await Resposta.json();

        if (Resposta.ok) {
            alert('Sucesso: ' + (resultado.mensagem || 'Operação realizada com sucesso!'));
            formulario.reset();
            window.location.href = "mapa_certo.html";
        } else {
            alert('Erro: ' + (resultado.erro || 'Ocorreu um erro.'));
        }
    } catch(erro) {
        console.error('Erro na conexão: ',erro);
        alert('Não foi possível conectar ao servidor python.')
    }
    })}} else {
        console.log('O check box nao esta marcado');
    }