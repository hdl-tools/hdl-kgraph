library ieee; use ieee.std_logic_1164.all;
use work.pk.all;
entity top is
  port (cks : in std_logic_vector(1 downto 0); rst, d : in std_logic;
        o : out std_logic_vector(7 downto 0));
  alias ck_a : std_logic is cks(0);
  alias eks : std_logic_vector(0 to 1) is cks;  -- eks(1) is cks(0)
end;
