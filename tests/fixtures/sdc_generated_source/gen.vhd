-- #413: gen.sv in VHDL (names match in any case, #423).
library ieee;
use ieee.std_logic_1164.all;
entity gleaf is
  port (ca, cg, d : in std_logic; q : out std_logic);
end entity;
architecture rtl of gleaf is
  signal div, a_q : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then div <= not div; end if;
  end process;
  process (div) begin
    if rising_edge(div) then a_q <= d; end if;
  end process;
  process (cg) begin
    if rising_edge(cg) then q <= a_q; end if;
  end process;
end architecture;
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cg1, cg2, d1, d2 : in std_logic; q1, q2 : out std_logic);
end entity;
architecture rtl of top is
begin
  p1 : entity work.gleaf port map (ca => ca, cg => cg1, d => d1, q => q1);
  p2 : entity work.gleaf port map (ca => ca, cg => cg2, d => d2, q => q2);
end architecture;
