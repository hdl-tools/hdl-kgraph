library ieee;
use ieee.std_logic_1164.all;
entity ent is
  generic (W : integer := 8; N : natural);
  port (CLK : in std_logic; D : in std_logic_vector(W-1 downto 0); Q : out std_logic);
end;
