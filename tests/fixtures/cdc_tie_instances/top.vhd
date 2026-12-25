-- The VHDL form of top.sv (#657).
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
  port (ca, cb, d, e : in std_logic; q1, q2 : out std_logic);
end entity;
architecture rtl of top is
  signal a_q, b_q, w1, w2 : std_logic;
begin
  process (ca) begin if rising_edge(ca) then a_q <= d; end if; end process;
  process (ca) begin if rising_edge(ca) then b_q <= e; end if; end process;
  u1 : entity work.bf port map (i => a_q, o => w1);
  u2 : entity work.bf port map (i => b_q, o => w2);
  process (cb) begin if rising_edge(cb) then q1 <= w1; end if; end process;
  process (cb) begin if rising_edge(cb) then q2 <= w2; end if; end process;
end architecture;
