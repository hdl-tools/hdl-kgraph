-- #190, #796: a VHDL 2-FF synchronizer: {n_flop, stages 2, structure, 1.0}.
-- Where a process is not understood, only the meta/sync names are evidence.
library ieee;
use ieee.std_logic_1164.all;

entity vhdl_sync is
  port (
    clk_a : in  std_logic;
    clk_b : in  std_logic;
    d     : in  std_logic;
    q     : out std_logic
  );
end entity;

architecture rtl of vhdl_sync is
  signal a_q    : std_logic;
  signal d_meta : std_logic;
  signal d_sync : std_logic;
begin
  launch : process (clk_a)
  begin
    if rising_edge(clk_a) then
      a_q <= d;
    end if;
  end process;

  capture : process (clk_b)
  begin
    if rising_edge(clk_b) then
      d_meta <= a_q;
      d_sync <= d_meta;
    end if;
  end process;

  q <= d_sync;
end architecture;
