-- The VHDL form of top.sv (#641): `rst_q` is an asynchronous reset and data.
library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, e : in std_logic; q, z : out std_logic);
end entity;
architecture rtl of top is
  signal rst_q, c : std_logic;
begin
  process (ca) begin if rising_edge(ca) then rst_q <= d; end if; end process;
  process (ca, rst_q) begin
    if rst_q = '0' then z <= '0'; elsif rising_edge(ca) then z <= e; end if;
  end process;
  c <= rst_q and e;
  process (cb) begin if rising_edge(cb) then q <= c; end if; end process;
end architecture;
