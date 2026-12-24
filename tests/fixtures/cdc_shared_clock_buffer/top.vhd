-- The VHDL form of top.sv (#658).
library ieee;
use ieee.std_logic_1164.all;
entity bf is
  port (i : in std_logic; o : out std_logic);
end entity;
architecture rtl of bf is
begin
  o <= i;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; q : out std_logic);
end entity;
architecture rtl of top is
  signal a_q, k : std_logic;
  signal v : std_logic_vector(1 downto 0);
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  u1 : entity work.bf port map (i => cb, o => k);
  u2 : entity work.bf port map (i => a_q and e, o => v(0));
  process (k) begin if rising_edge(k) then q <= v(0); end if; end process;
end architecture;
