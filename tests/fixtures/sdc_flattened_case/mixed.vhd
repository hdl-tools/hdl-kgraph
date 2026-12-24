-- #479: the VHDL level of mixed.sv.
library ieee;
use ieee.std_logic_1164.all;
entity vmid is
  port (ca, cb, d, s : in std_logic);
end entity;
architecture rtl of vmid is
begin
  U: entity work.smid port map (ca => ca, cb => cb, d => d, s => s);
end architecture;
