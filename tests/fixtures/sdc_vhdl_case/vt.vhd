-- A VHDL top instancing an SV leaf (sleaf.sv) twice: U_X and U_W.
library ieee; use ieee.std_logic_1164.all;
entity vtop is port (ca, cb, d0, d1 : in std_logic; q0, q1 : out std_logic); end entity;
architecture rtl of vtop is
begin
  U_X : entity work.sleaf port map (ca => ca, cb => cb, d => d0, q => q0);
  U_W : entity work.sleaf port map (ca => ca, cb => cb, d => d1, q => q1);
end architecture;
