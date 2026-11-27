const switchBtn = document.getElementById('switchBtn');
const opcoes = document.querySelectorAll('.opcao');

switchBtn.addEventListener('click', () => {
    switchBtn.classList.toggle('right');

    opcoes.forEach(opcao => {
        opcao.classList.toggle('active');
    });
    const abaAtivada = switchBtn.classList.container('right') ? 'cadastrar' : 'entrar';
    console.log("Aba selecionada:",abaAtivada);
})