-- A VHDL leaf: N launched on ca, read on cb (unsynchronized).
library ieee; use ieee.std_logic_1164.all;
entity vleaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of vleaf is
  signal N : std_logic;
begin
  process (ca) begin if rising_edge(ca) then N <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= N; end if; end process;
end architecture;
